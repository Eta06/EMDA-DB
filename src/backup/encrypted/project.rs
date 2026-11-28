use super::{
    BackupInfo, EncryptedLog, FullLogBackupLimits, FullLogRestoreLimits, RestorePoint, create_in,
    restore_native_reader, verify_encrypted_archive_prefix,
};
use crate::publication_outcome::{self, PublicationFailure, Tracker};
use crate::{Store, StoreRecoveryLimits, directory, record, staging};
use hmac::{Hmac, Mac};
use sha2::{Digest, Sha256};
use std::fs::OpenOptions;
use std::io::{self, Read, Write};
use std::path::Path;

const MEMBERS: [&str; 2] = ["data", "sql"];
const MAGIC: &[u8; 8] = b"EMDAPRJ1";
const HEADER_BYTES: usize = 88;
const MANIFEST_BYTES: usize = HEADER_BYTES + 32;

/// Authenticates a checkpoint manifest and reports its data and SQL
/// boundaries. This does not verify any follower archive.
pub fn encrypted_project_checkpoint_offsets(
    checkpoint: impl AsRef<Path>,
    archive_key: &[u8; 32],
) -> io::Result<[u64; 2]> {
    let manifest = read_manifest(checkpoint.as_ref(), archive_key)?;
    Ok([
        decode_info(&manifest, 0).log_len,
        decode_info(&manifest, 1).log_len,
    ])
}

/// Verifies both retained archives and their prefixes against the signed
/// checkpoint. The scan budget applies to the sum of all verification passes.
pub fn verify_encrypted_project_replica_checkpoint(
    directory: impl AsRef<Path>,
    archive_key: &[u8; 32],
    max_scan_bytes: u64,
) -> io::Result<()> {
    let directory = directory.as_ref();
    let checkpoint = read_manifest(directory, archive_key)?;
    let data = open_archive(&directory.join("data.emda"), archive_key)?;
    let sql = open_archive(&directory.join("sql.emda"), archive_key)?;
    let points = [decode_info(&checkpoint, 0), decode_info(&checkpoint, 1)];
    super::check_scan_limit(
        [
            data.1.log_len,
            sql.1.log_len,
            points[0].log_len,
            points[1].log_len,
        ]
        .into_iter()
        .try_fold(0_u64, u64::checked_add),
        Some(max_scan_bytes),
        "project replica verification exceeds configured scan limit",
    )?;
    for (archive, point) in [data, sql].into_iter().zip(points) {
        verify_encrypted_archive_prefix(
            archive,
            Some(RestorePoint {
                log_len: point.log_len,
                digest: Some(point.digest),
            }),
        )?;
    }
    Ok(())
}

/// Captures a stopped project's data and SQL stores under both exclusive
/// locks. Limits apply independently to each member. The archive directory
/// is published only after both archives and their authenticated manifest.
pub fn backup_encrypted_project(
    source: impl AsRef<Path>,
    destination: impl AsRef<Path>,
    archive_key: &[u8; 32],
    source_store_key: Option<&[u8; 32]>,
    limits: FullLogBackupLimits,
) -> Result<(), PublicationFailure> {
    publication_outcome::track(|tracker| {
        let source = source.as_ref();
        let destination = destination.as_ref();
        let parent = super::available_parent_directory(destination)?;
        let max_log_bytes = [
            limits.max_file_bytes,
            limits.max_log_scan_bytes.map(|bytes| bytes / 2),
        ]
        .into_iter()
        .flatten()
        .min();
        let open_store = |name| {
            let path = source.join(name);
            if !path.symlink_metadata()?.is_dir()
                || !path.join("records.log").symlink_metadata()?.is_file()
            {
                return Err(io::Error::other("expected an existing project store"));
            }
            match source_store_key {
                Some(key) => Store::open_encrypted_with_limits(
                    path,
                    key,
                    StoreRecoveryLimits {
                        max_log_bytes,
                        ..Default::default()
                    },
                ),
                None => Store::open_with_limits(path, max_log_bytes, None),
            }
        };
        let stores = [open_store(MEMBERS[0])?, open_store(MEMBERS[1])?];
        let mut stage = staging::Stage::directory(parent)?;
        let manifest_path = stage.path().join("manifest");
        let mut manifest = [0; MANIFEST_BYTES];
        manifest[..8].copy_from_slice(MAGIC);
        for (index, (member, store)) in MEMBERS.into_iter().zip(&stores).enumerate() {
            let archive = stage.path().join(format!("{member}.emda"));
            publication_outcome::track(|child| {
                store.backup_using(&archive, |log, archive| {
                    create_in(log, archive, stage.path(), limits, archive_key, child)
                })
            })
            .map_err(io::Error::other)?;
            let (_, info) = open_archive(&archive, archive_key)?;
            encode_info(&mut manifest, index, &info);
        }
        sign_manifest(&mut manifest, archive_key);
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(manifest_path)?;
        file.write_all(&manifest)?;
        file.sync_all()?;
        publish(&mut stage, destination, parent, tracker)
    })
}

/// Captures a common witnessed point across both live project stores and
/// returns the authenticated project manifest without copying either log.
/// The scan budget applies to the sum of both captured log lengths.
pub fn capture_encrypted_project_checkpoint(
    data: &Store,
    sql: &Store,
    archive_key: &[u8; 32],
    max_scan_bytes: u64,
) -> io::Result<[u8; MANIFEST_BYTES]> {
    let members = Store::capture_replication_pair(data, sql)?;
    sign_checkpoint_members(members, archive_key, max_scan_bytes)
}

pub(crate) fn sign_checkpoint_members(
    members: [(&crate::log::Log, u64); 2],
    archive_key: &[u8; 32],
    max_scan_bytes: u64,
) -> io::Result<[u8; MANIFEST_BYTES]> {
    super::check_scan_limit(
        members[0].1.checked_add(members[1].1),
        Some(max_scan_bytes),
        "project checkpoint exceeds configured scan limit",
    )?;
    let mut manifest = [0; MANIFEST_BYTES];
    manifest[..8].copy_from_slice(MAGIC);
    for (index, (log, log_len)) in members.into_iter().enumerate() {
        if log.is_legacy() {
            return Err(record::invalid_data(
                "project checkpoint requires witnessed stores",
            ));
        }
        let mut digest = Sha256::new();
        log.visit_records_with_digest(0, log_len, log_len, &mut digest, |_, _| Ok(()))?;
        let info = BackupInfo {
            log_len,
            digest: digest.finalize().into(),
        };
        encode_info(&mut manifest, index, &info);
    }
    sign_manifest(&mut manifest, archive_key);
    Ok(manifest)
}

/// Authenticates the project manifest and both member archives, then
/// publishes both native encrypted stores together at an absent path.
/// Limits apply independently to each member.
pub fn restore_encrypted_project(
    source: impl AsRef<Path>,
    destination: impl AsRef<Path>,
    archive_key: &[u8; 32],
    store_key: &[u8; 32],
    limits: FullLogRestoreLimits,
) -> Result<(), PublicationFailure> {
    restore_project(
        source.as_ref(),
        None,
        destination.as_ref(),
        archive_key,
        store_key,
        limits,
    )
}

/// Restores both members to the paired boundaries of an earlier authenticated
/// project manifest. Both later archives must contain the exact earlier
/// prefixes. The two native stores are published as one directory.
pub fn restore_encrypted_project_at(
    source: impl AsRef<Path>,
    checkpoint: impl AsRef<Path>,
    destination: impl AsRef<Path>,
    archive_key: &[u8; 32],
    store_key: &[u8; 32],
    limits: FullLogRestoreLimits,
) -> Result<(), PublicationFailure> {
    restore_project(
        source.as_ref(),
        Some(checkpoint.as_ref()),
        destination.as_ref(),
        archive_key,
        store_key,
        limits,
    )
}

/// Restores two individually followed archives at a shared authenticated
/// project checkpoint. The archive paths are ordered data then SQL.
pub fn restore_encrypted_project_replica_at(
    archives: [&Path; 2],
    checkpoint: impl AsRef<Path>,
    destination: impl AsRef<Path>,
    archive_key: &[u8; 32],
    store_key: &[u8; 32],
    limits: FullLogRestoreLimits,
) -> Result<(), PublicationFailure> {
    publication_outcome::track(|tracker| {
        let destination = destination.as_ref();
        let parent = super::available_parent_directory(destination)?;
        let checkpoint = read_manifest(checkpoint.as_ref(), archive_key)?;
        let members = [
            open_archive(archives[0], archive_key)?,
            open_archive(archives[1], archive_key)?,
        ];
        restore_members(
            members,
            Some(&checkpoint),
            (destination, parent),
            store_key,
            limits,
            tracker,
        )
    })
}

/// Restores a retained checkpoint into a child of a private stage and returns
/// the exact authenticated boundaries used for that restore.
#[cfg(feature = "server")]
pub(crate) fn restore_staged_checkpoint(
    source: &Path,
    stage: &staging::Stage,
    child: &std::ffi::OsStr,
    archive_key: &[u8; 32],
    store_key: &[u8; 32],
    limits: FullLogRestoreLimits,
) -> io::Result<(std::path::PathBuf, [u64; 2], [u8; 32])> {
    let destination = stage.child_path(child)?;
    let manifest = read_manifest(source, archive_key)?;
    let members = [
        open_archive(&source.join("data.emda"), archive_key)?,
        open_archive(&source.join("sql.emda"), archive_key)?,
    ];
    restore_members(
        members,
        Some(&manifest),
        (&destination, stage.path()),
        store_key,
        limits,
        &Tracker::default(),
    )?;
    Ok((
        destination,
        [
            decode_info(&manifest, 0).log_len,
            decode_info(&manifest, 1).log_len,
        ],
        Sha256::digest(manifest).into(),
    ))
}

/// A pair of authenticated checkpoints from one retained archive lineage.
/// Suffix visits stay private until both members and boundaries are verified.
#[cfg(feature = "server")]
pub(crate) struct ProjectCheckpointSuffix {
    pub(crate) base_offsets: [u64; 2],
    pub(crate) base_digest: [u8; 32],
    pub(crate) head_offsets: [u64; 2],
    pub(crate) head_digest: [u8; 32],
}

#[cfg(feature = "server")]
pub(crate) fn visit_project_checkpoint_suffix(
    base: &Path,
    head: &Path,
    archive_key: &[u8; 32],
    limits: FullLogRestoreLimits,
    mut visit: impl FnMut(&crate::log::Log, &[u8], Option<crate::log::ValueLocation>) -> io::Result<()>,
) -> io::Result<ProjectCheckpointSuffix> {
    let base_manifest = read_manifest(base, archive_key)?;
    let head_manifest = read_manifest(head, archive_key)?;
    let mut base_offsets = [0; 2];
    let mut head_offsets = [0; 2];
    // Validate the SQL lane first. A KV migration cannot propagate SQL writes.
    for index in [1, 0] {
        let (reader, archive) =
            open_archive(&head.join(format!("{}.emda", MEMBERS[index])), archive_key)?;
        let base = decode_info(&base_manifest, index);
        let head = decode_info(&head_manifest, index);
        let Some(delta) = head.log_len.checked_sub(base.log_len) else {
            return Err(record::invalid_data(
                "checkpoint suffix cannot go backwards",
            ));
        };
        if base.log_len < crate::witness::LOG_HEADER_SIZE as u64
            || head.log_len > archive.log_len
            || limits.max_log_bytes.is_some_and(|cap| head.log_len > cap)
        {
            return Err(record::invalid_data(
                "checkpoint suffix boundaries are outside limits",
            ));
        }
        // Bound verification of the complete archive, hashing through the
        // head, and value reads from the suffix.
        super::check_scan_limit(
            archive
                .log_len
                .checked_add(head.log_len)
                .and_then(|sum| sum.checked_add(delta)),
            limits.max_log_scan_bytes,
            "checkpoint suffix exceeds configured scan byte limit",
        )?;
        let log =
            crate::log::Log::verify_io_digest(Box::new(reader), archive.log_len, &archive.digest)?;
        if log.is_legacy() {
            return Err(record::invalid_data(
                "checkpoint suffix requires a witnessed archive",
            ));
        }
        let mut digest = Sha256::new();
        log.visit_records_with_digest(0, base.log_len, base.log_len, &mut digest, |_, _| Ok(()))?;
        if <[u8; 32]>::from(digest.clone().finalize()) != base.digest {
            return Err(record::invalid_data(
                "base checkpoint is not a prefix of head archive",
            ));
        }
        if delta != 0 {
            if index == 1 {
                return Err(record::invalid_data("KV shard SQL checkpoint changed"));
            }
            log.visit_records_with_digest(
                base.log_len,
                head.log_len,
                head.log_len,
                &mut digest,
                |key, location| visit(&log, &key, location),
            )?;
        }
        if <[u8; 32]>::from(digest.finalize()) != head.digest {
            return Err(record::invalid_data(
                "head checkpoint is not a prefix of head archive",
            ));
        }
        base_offsets[index] = base.log_len;
        head_offsets[index] = head.log_len;
    }
    Ok(ProjectCheckpointSuffix {
        base_offsets,
        base_digest: Sha256::digest(base_manifest).into(),
        head_offsets,
        head_digest: Sha256::digest(head_manifest).into(),
    })
}

fn restore_project(
    source: &Path,
    checkpoint: Option<&Path>,
    destination: &Path,
    archive_key: &[u8; 32],
    store_key: &[u8; 32],
    limits: FullLogRestoreLimits,
) -> Result<(), PublicationFailure> {
    publication_outcome::track(|tracker| {
        let parent = super::available_parent_directory(destination)?;
        let manifest = read_manifest(source, archive_key)?;
        let checkpoint = checkpoint
            .map(|path| read_manifest(path, archive_key))
            .transpose()?;
        let open_member = |index: usize| {
            let archive = source.join(format!("{}.emda", MEMBERS[index]));
            let (reader, info) = open_archive(&archive, archive_key)?;
            let mut observed = [0; MANIFEST_BYTES];
            encode_info(&mut observed, index, &info);
            let range = info_range(index);
            if observed[range.clone()] != manifest[range] {
                return Err(record::invalid_data(
                    "project archive member does not match the manifest",
                ));
            }
            Ok((reader, info))
        };
        let members = [open_member(0)?, open_member(1)?];
        restore_members(
            members,
            checkpoint.as_ref(),
            (destination, parent),
            store_key,
            limits,
            tracker,
        )
    })
}

fn restore_members(
    members: [(EncryptedLog, BackupInfo); 2],
    checkpoint: Option<&[u8; MANIFEST_BYTES]>,
    (destination, parent): (&Path, &Path),
    store_key: &[u8; 32],
    limits: FullLogRestoreLimits,
    tracker: &Tracker,
) -> io::Result<()> {
    let mut stage = staging::Stage::directory(parent)?;
    for (index, (name, member)) in MEMBERS.into_iter().zip(members).enumerate() {
        let point = checkpoint.map(|checkpoint| {
            let info = decode_info(checkpoint, index);
            RestorePoint {
                log_len: info.log_len,
                digest: Some(info.digest),
            }
        });
        publication_outcome::track(|child| {
            restore_native_reader(
                member,
                (&stage.path().join(name), stage.path()),
                limits,
                store_key,
                point,
                child,
            )
        })
        .map_err(io::Error::other)?;
    }
    publish(&mut stage, destination, parent, tracker)
}

fn open_archive(path: &Path, key: &[u8; 32]) -> io::Result<(EncryptedLog, BackupInfo)> {
    let file =
        directory::open_regular_readonly(path, "project archive member is not a regular file")?;
    EncryptedLog::open(file, key)
}

fn info_range(index: usize) -> std::ops::Range<usize> {
    let start = 8 + 40 * index;
    start..start + 40
}

fn encode_info(manifest: &mut [u8; MANIFEST_BYTES], index: usize, info: &BackupInfo) {
    let entry = &mut manifest[info_range(index)];
    entry[..8].copy_from_slice(&info.log_len.to_le_bytes());
    entry[8..].copy_from_slice(&info.digest);
}

fn decode_info(manifest: &[u8; MANIFEST_BYTES], index: usize) -> BackupInfo {
    let entry = &manifest[info_range(index)];
    BackupInfo {
        log_len: u64::from_le_bytes(entry[..8].try_into().expect("manifest length field")),
        digest: entry[8..].try_into().expect("manifest digest field"),
    }
}

fn manifest_mac(key: &[u8; 32]) -> Hmac<Sha256> {
    let mut mac = Hmac::<Sha256>::new_from_slice(key).expect("fixed HMAC key length");
    mac.update(b"EMDA project archive manifest v1");
    mac
}

fn sign_manifest(manifest: &mut [u8; MANIFEST_BYTES], key: &[u8; 32]) {
    let mut mac = manifest_mac(key);
    mac.update(&manifest[..HEADER_BYTES]);
    manifest[HEADER_BYTES..].copy_from_slice(&mac.finalize().into_bytes());
}

fn read_manifest(source: &Path, key: &[u8; 32]) -> io::Result<[u8; MANIFEST_BYTES]> {
    let mut file = directory::open_regular_readonly(
        &source.join("manifest"),
        "project manifest is not a regular file",
    )?;
    let mut manifest = [0; MANIFEST_BYTES];
    file.read_exact(&mut manifest)?;
    let mut extra = [0; 1];
    if file.read(&mut extra)? != 0 {
        return Err(record::invalid_data(
            "unrecognized project archive manifest",
        ));
    }
    verify_manifest(&manifest, key)?;
    Ok(manifest)
}

fn verify_manifest(manifest: &[u8; MANIFEST_BYTES], key: &[u8; 32]) -> io::Result<()> {
    if &manifest[..8] != MAGIC {
        return Err(record::invalid_data(
            "unrecognized project archive manifest",
        ));
    }
    let mut mac = manifest_mac(key);
    mac.update(&manifest[..HEADER_BYTES]);
    mac.verify_slice(&manifest[HEADER_BYTES..])
        .map_err(|_| record::invalid_data("project archive manifest authentication failed"))?;
    Ok(())
}

#[cfg(feature = "server")]
pub(crate) fn authenticated_offsets(
    manifest: &[u8; MANIFEST_BYTES],
    key: &[u8; 32],
) -> io::Result<[u64; 2]> {
    verify_manifest(manifest, key)?;
    Ok([
        decode_info(manifest, 0).log_len,
        decode_info(manifest, 1).log_len,
    ])
}

fn publish(
    stage: &mut staging::Stage,
    destination: &Path,
    parent: &Path,
    tracker: &Tracker,
) -> io::Result<()> {
    directory::sync_existing(stage.path())?;
    tracker.begin_publication();
    stage.publish(destination)?;
    directory::sync_existing(parent)?;
    stage.publication_synchronized();
    Ok(())
}
