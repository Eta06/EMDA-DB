//! Rebuildable SQL projection bound to a verified canonical log prefix.
use super::packed_scan::{Block, MAX_BYTES, PackedScan};
use crate::log::Log;
use crate::log_io::LogIo;
use hmac::{Hmac, Mac};
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;
use std::fs::File;
use std::io::{self, BufReader, BufWriter, Read, Write};
use std::path::Path;
use std::sync::{Arc, Weak};
use std::time::Instant;

const MAGIC: &[u8; 8] = b"EMDASPK1";
const MAX_BLOCKS: usize = 128;
const MAX_FILE_WITH_DIRECTORY: u64 = MAX_BYTES as u64 + 2048;
const MAX_PREFIX: u64 = 64 << 20;
const MAX_SUFFIX: u64 = 1 << 20;
const MAX_SUFFIX_OPS: u64 = 4096;
pub(super) const MAX_UPDATES: usize = 1024;

pub(super) fn check_deadline(deadline: Option<Instant>) -> io::Result<()> {
    if deadline.is_some_and(|end| Instant::now() >= end) {
        return Err(io::Error::new(
            io::ErrorKind::TimedOut,
            "SQL projection deadline exceeded",
        ));
    }
    Ok(())
}

#[derive(Clone, Copy)]
pub(super) struct Binding {
    pub(super) end: u64,
    hash: [u8; 32],
}

pub(super) fn source_binding(log: &Log, end: u64) -> io::Result<Binding> {
    if end > MAX_PREFIX || !log.plaintext_projection_allowed() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "projection source is encrypted or exceeds 64 MiB",
        ));
    }
    Ok(Binding {
        end,
        hash: digest(end, |bytes, offset| log.read_bytes(bytes, offset))?,
    })
}

#[derive(Clone)]
pub(super) struct VerifiedTail {
    log: Weak<Log>,
    end: u64,
    hash: Sha256,
}

impl VerifiedTail {
    pub(super) fn binding(&self) -> Option<Binding> {
        (self.end <= MAX_PREFIX).then(|| Binding {
            end: self.end,
            hash: self.hash.clone().finalize().into(),
        })
    }
}

pub(super) struct ChangeSet {
    pub(super) ids: BTreeSet<String>,
    pub(super) tail: VerifiedTail,
}

pub(super) fn changes(
    log: &Arc<Log>,
    end: u64,
    binding: Binding,
    keys: &ProjectionKeys,
    deadline: Option<Instant>,
) -> io::Result<Option<ChangeSet>> {
    if !can_read(log, binding.end, end) {
        return Ok(None);
    }
    let hash = hash_prefix(binding.end, |bytes, offset| {
        check_deadline(deadline)?;
        log.read_bytes(bytes, offset)
    })?;
    let verified: [u8; 32] = hash.clone().finalize().into();
    if verified != binding.hash {
        return Ok(None);
    }
    Ok(
        match read_changes(log, binding.end, end, keys, hash, deadline)? {
            TailRefresh::Changes(changes) => Some(changes),
            TailRefresh::Rebuild(_) | TailRefresh::Disable => None,
        },
    )
}

pub(super) struct ProjectionKeys {
    pub(super) prefix: Vec<u8>,
    pub(super) metadata: Vec<u8>,
    pub(super) catalog: Vec<u8>,
}

pub(super) enum TailRefresh {
    Changes(ChangeSet),
    Rebuild(VerifiedTail),
    Disable,
}

pub(super) fn refresh(
    log: &Arc<Log>,
    end: u64,
    prior: &VerifiedTail,
    keys: &ProjectionKeys,
    deadline: Option<Instant>,
) -> io::Result<TailRefresh> {
    if !Weak::ptr_eq(&prior.log, &Arc::downgrade(log)) || !can_read(log, prior.end, end) {
        return Ok(TailRefresh::Disable);
    }
    read_changes(log, prior.end, end, keys, prior.hash.clone(), deadline)
}

fn can_read(log: &Log, start: u64, end: u64) -> bool {
    start <= end && end - start <= MAX_SUFFIX && log.plaintext_projection_allowed()
}

fn read_changes(
    log: &Arc<Log>,
    start: u64,
    end: u64,
    keys: &ProjectionKeys,
    mut hash: Sha256,
    deadline: Option<Instant>,
) -> io::Result<TailRefresh> {
    let mut ids = BTreeSet::new();
    let mut operations = 0;
    let mut disable = false;
    let mut rebuild = false;
    log.visit_records_with_digest(start, end, end, &mut hash, |key, _| {
        check_deadline(deadline)?;
        operations += 1;
        rebuild |= operations > MAX_SUFFIX_OPS;
        disable |= key.as_ref() == keys.metadata || key.as_ref() == keys.catalog;
        if !disable && !rebuild {
            if let Some(id) = key.strip_prefix(keys.prefix.as_slice()) {
                if let Ok(id) = std::str::from_utf8(id) {
                    ids.insert(id.to_owned());
                } else {
                    disable = true;
                }
                rebuild |= ids.len() > MAX_UPDATES;
            }
        }
        Ok(())
    })?;
    if disable {
        return Ok(TailRefresh::Disable);
    }
    let tail = VerifiedTail {
        log: Arc::downgrade(log),
        end,
        hash,
    };
    if rebuild {
        return Ok(TailRefresh::Rebuild(tail));
    }
    Ok(TailRefresh::Changes(ChangeSet { ids, tail }))
}

fn write_projection(file: &File, binding: &Binding, scan: &PackedScan) -> io::Result<()> {
    let mut writer = BufWriter::new(file);
    writer.write_all(MAGIC)?;
    writer.write_all(&binding.end.to_le_bytes())?;
    writer.write_all(&binding.hash)?;
    writer.write_all(&(scan.table.len() as u16).to_le_bytes())?;
    writer.write_all(scan.table.as_bytes())?;
    writer.write_all(&(scan.blocks.len() as u16).to_le_bytes())?;
    for block in &scan.blocks {
        writer.write_all(&(block.rows as u16).to_le_bytes())?;
        writer.write_all(&(block.len as u32).to_le_bytes())?;
        writer.write_all(&block.checksum.to_le_bytes())?;
    }
    chunks(scan.bytes as u64, |buffer, offset| {
        LogIo::read_exact_at(&scan.file, buffer, scan.data_start + offset)?;
        writer.write_all(buffer)
    })?;
    writer.flush()?;
    drop(writer);
    Ok(())
}

const AUTH_TAG_BYTES: u64 = 32;
const AUTH_DOMAIN: &[u8] = b"EMDA managed SQL projection v1";

pub(super) fn managed_path(path: &Path) -> io::Result<std::path::PathBuf> {
    let parent = crate::backup::parent_directory(path)?.canonicalize()?;
    Ok(parent.join(path.file_name().expect("validated path")))
}

pub(super) fn load_managed(
    path: &Path,
    key: &[u8; 32],
) -> io::Result<Option<(Binding, PackedScan, [u8; 32])>> {
    load_managed_until(path, key, None)
}

pub(super) fn load_managed_until(
    path: &Path,
    key: &[u8; 32],
    deadline: Option<Instant>,
) -> io::Result<Option<(Binding, PackedScan, [u8; 32])>> {
    check_deadline(deadline)?;
    let file = match crate::directory::open_regular_readonly(path, "invalid managed SQL projection")
    {
        Ok(file) => file,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(error),
    };
    let size = file.metadata()?.len();
    let length = size
        .checked_sub(AUTH_TAG_BYTES)
        .filter(|&n| n <= MAX_FILE_WITH_DIRECTORY)
        .ok_or_else(invalid)?;
    let mut expected = [0; 32];
    LogIo::read_exact_at(&file, &mut expected, length)?;
    let hash = digest(length, |bytes, offset| {
        check_deadline(deadline)?;
        LogIo::read_exact_at(&file, bytes, offset)
    })?;
    mac(key, &hash)
        .verify_slice(&expected)
        .map_err(|_| invalid())?;
    let (binding, packed) = parse(file, length)?;
    check_deadline(deadline)?;
    Ok(Some((binding, packed, expected)))
}

pub(super) fn publish_managed(
    path: &Path,
    key: &[u8; 32],
    expected: Option<[u8; 32]>,
    binding: &Binding,
    scan: &PackedScan,
) -> io::Result<[u8; 32]> {
    publish_managed_with(
        path,
        key,
        expected,
        binding,
        scan,
        |_| Ok(()),
        crate::directory::sync_existing,
    )
}

fn publish_managed_with(
    path: &Path,
    key: &[u8; 32],
    expected: Option<[u8; 32]>,
    binding: &Binding,
    scan: &PackedScan,
    before_replace: impl FnOnce(&crate::store_lock::StoreLock) -> io::Result<()>,
    sync_parent: impl FnOnce(&Path) -> io::Result<()>,
) -> io::Result<[u8; 32]> {
    let parent = crate::backup::parent_directory(path)?;
    let mut anchor = path.as_os_str().to_os_string();
    anchor.push(".lock");
    use rustix::fs::{Mode, OFlags, open};
    let lock = File::from(open(
        Path::new(&anchor),
        OFlags::RDWR | OFlags::CREATE | OFlags::NOFOLLOW | OFlags::CLOEXEC | OFlags::NONBLOCK,
        Mode::RUSR | Mode::WUSR,
    )?);
    if !lock.metadata()?.is_file() {
        return Err(invalid());
    }
    fs2::FileExt::try_lock_exclusive(&lock)?;
    let lock = crate::store_lock::StoreLock::acquired(lock);
    let current = load_managed(path, key)?;
    if current.as_ref().map(|(_, _, tag)| *tag) != expected {
        return Err(io::Error::other(
            "managed SQL projection changed during publication",
        ));
    }
    if current
        .as_ref()
        .is_some_and(|(old, _, _)| old.end > binding.end)
    {
        return Err(io::Error::other("managed SQL projection would regress"));
    }
    let (mut stage, mut file) = crate::staging::Stage::file(parent)?;
    write_projection(&file, binding, scan)?;
    let hash = digest(file.metadata()?.len(), |bytes, offset| {
        LogIo::read_exact_at(&file, bytes, offset)
    })?;
    let tag: [u8; 32] = mac(key, &hash).finalize().into_bytes().into();
    file.write_all(&tag)?;
    file.sync_all()?;
    before_replace(&lock)?;
    stage.replace_file(path)?;
    sync_parent(parent)?;
    stage.publication_synchronized();
    Ok(tag)
}

pub(super) struct Managed {
    pub(super) path: std::path::PathBuf,
    key: [u8; 32],
    status: parking_lot::Mutex<Status>,
}

struct Status {
    tag: Option<[u8; 32]>,
    error: Option<String>,
}

impl Managed {
    pub(super) fn new(path: std::path::PathBuf, key: [u8; 32], tag: Option<[u8; 32]>) -> Self {
        Self {
            path,
            key,
            status: parking_lot::Mutex::new(Status { tag, error: None }),
        }
    }

    pub(super) fn publish(&self, binding: &Binding, scan: &PackedScan) -> io::Result<()> {
        let mut status = self.status.lock();
        match publish_managed(&self.path, &self.key, status.tag, binding, scan) {
            Ok(tag) => {
                status.tag = Some(tag);
                status.error = None;
                Ok(())
            }
            Err(error) => {
                status.error = Some(error.to_string());
                Err(error)
            }
        }
    }

    pub(super) fn error(&self) -> Option<String> {
        self.status.lock().error.clone()
    }
}

fn mac(key: &[u8; 32], digest: &[u8; 32]) -> Hmac<Sha256> {
    let mut mac = Hmac::<Sha256>::new_from_slice(key).expect("supported HMAC key");
    mac.update(AUTH_DOMAIN);
    mac.update(digest);
    mac
}

fn parse(file: File, length: u64) -> io::Result<(Binding, PackedScan)> {
    fn bytes<const N: usize>(reader: &mut impl Read) -> io::Result<[u8; N]> {
        let mut bytes = [0; N];
        reader.read_exact(&mut bytes)?;
        Ok(bytes)
    }
    let mut read = BufReader::new(&file);
    if bytes::<8>(&mut read)? != *MAGIC {
        return Err(invalid());
    }
    let end = u64::from_le_bytes(bytes(&mut read)?);
    if end == 0 || end > MAX_PREFIX {
        return Err(invalid());
    }
    let hash = bytes(&mut read)?;
    let name_len = u16::from_le_bytes(bytes(&mut read)?) as usize;
    if !(1..=128).contains(&name_len) {
        return Err(invalid());
    }
    let mut name = vec![0; name_len];
    read.read_exact(&mut name)?;
    let table = String::from_utf8(name).map_err(|_| invalid())?;
    let count = u16::from_le_bytes(bytes(&mut read)?) as usize;
    if count > MAX_BLOCKS {
        return Err(invalid());
    }
    let mut blocks = Vec::with_capacity(count);
    let mut size = 0_usize;
    for _ in 0..count {
        let rows = u16::from_le_bytes(bytes(&mut read)?) as usize;
        let len = u32::from_le_bytes(bytes(&mut read)?) as usize;
        let checksum = u32::from_le_bytes(bytes(&mut read)?);
        size = size.checked_add(len).ok_or_else(invalid)?;
        if !(1..=1024).contains(&rows) || len == 0 || size > MAX_BYTES {
            return Err(invalid());
        }
        blocks.push(Block {
            rows,
            len,
            checksum,
        });
    }
    let data_start = (52 + name_len + count * 10) as u64;
    if data_start + size as u64 != length {
        return Err(invalid());
    }
    drop(read);
    Ok((
        Binding { end, hash },
        PackedScan {
            table,
            file,
            blocks,
            bytes: size,
            data_start,
        },
    ))
}

fn invalid() -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidData,
        "invalid SQL projection directory",
    )
}

fn digest(end: u64, read: impl FnMut(&mut [u8], u64) -> io::Result<()>) -> io::Result<[u8; 32]> {
    Ok(hash_prefix(end, read)?.finalize().into())
}

fn hash_prefix(
    end: u64,
    mut read: impl FnMut(&mut [u8], u64) -> io::Result<()>,
) -> io::Result<Sha256> {
    let mut hash = Sha256::new();
    chunks(end, |bytes, offset| {
        read(bytes, offset)?;
        hash.update(bytes);
        Ok(())
    })?;
    Ok(hash)
}

fn chunks(end: u64, mut visit: impl FnMut(&mut [u8], u64) -> io::Result<()>) -> io::Result<()> {
    let mut buf = vec![0; 128 << 10];
    let mut offset = 0;
    while offset < end {
        let next = (end - offset).min(buf.len() as u64) as usize;
        visit(&mut buf[..next], offset)?;
        offset += next as u64;
    }
    Ok(())
}

#[cfg(test)]
mod managed_tests {
    use super::*;

    fn empty() -> PackedScan {
        PackedScan {
            table: "events".into(),
            file: tempfile::tempfile().unwrap(),
            blocks: Vec::new(),
            bytes: 0,
            data_start: 0,
        }
    }

    #[test]
    fn authenticated_replacement_preserves_valid_artifacts_on_failure_boundaries() {
        let root = tempfile::tempdir().unwrap();
        let file = root.path().join("events.pack");
        let key = [53; 32];
        let first = Binding {
            end: 32,
            hash: [1; 32],
        };
        let second = Binding {
            end: 64,
            hash: [2; 32],
        };
        let scan = empty();
        let tag = publish_managed(&file, &key, None, &first, &scan).unwrap();
        let previous_bytes = std::fs::read(&file).unwrap();
        let lock = File::open(root.path().join("events.pack.lock")).unwrap();
        fs2::FileExt::lock_exclusive(&lock).unwrap();
        // Model a descriptor duplicated by a concurrent process spawn.
        let _duplicated_lock = lock.try_clone().unwrap();
        assert_eq!(
            publish_managed(&file, &key, Some(tag), &second, &scan)
                .unwrap_err()
                .kind(),
            io::ErrorKind::WouldBlock
        );
        assert_eq!(std::fs::read(&file).unwrap(), previous_bytes);
        fs2::FileExt::unlock(&lock).unwrap();
        drop(lock);

        let mut inherited_descriptor = None;
        let failed = publish_managed_with(
            &file,
            &key,
            Some(tag),
            &second,
            &scan,
            |lock| {
                // Keep a duplicate of the publication's own descriptor
                // alive while the next publisher acquires the lock.
                inherited_descriptor = Some(lock.duplicate_descriptor()?);
                Err(io::Error::from_raw_os_error(
                    rustix::io::Errno::NOSPC.raw_os_error(),
                ))
            },
            |_| Ok(()),
        );
        assert_eq!(
            failed.unwrap_err().raw_os_error(),
            Some(rustix::io::Errno::NOSPC.raw_os_error())
        );
        assert_eq!(std::fs::read(&file).unwrap(), previous_bytes);
        assert_eq!(load_managed(&file, &key).unwrap().unwrap().0.end, first.end);

        let failed = publish_managed_with(
            &file,
            &key,
            Some(tag),
            &second,
            &scan,
            |_| Ok(()),
            |_| Err(io::Error::other("injected parent sync failure")),
        );
        assert_eq!(
            failed.unwrap_err().to_string(),
            "injected parent sync failure"
        );
        assert!(inherited_descriptor.is_some());
        drop(inherited_descriptor);
        let (binding, _, new_tag) = load_managed(&file, &key).unwrap().unwrap();
        assert_eq!(binding.end, second.end);
        assert_ne!(tag, new_tag);
        assert!(publish_managed(&file, &key, Some(tag), &second, &scan).is_err());
        assert!(publish_managed(&file, &key, Some(new_tag), &first, &scan).is_err());
        assert!(load_managed(&file, &[54; 32]).is_err());
        let mut broken = std::fs::read(&file).unwrap();
        broken[16] ^= 1;
        std::fs::write(&file, broken).unwrap();
        assert!(load_managed(&file, &key).is_err());
    }

    #[test]
    fn interrupted_writer_reopens_the_valid_published_generation() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join("events.pack");
        let key = [53; 32];
        let scan = empty();
        publish_managed(
            &path,
            &key,
            None,
            &Binding {
                end: 32,
                hash: [1; 32],
            },
            &scan,
        )
        .unwrap();
        for (phase, end) in [("before", 32), ("after", 64)] {
            let child = std::process::Command::new(std::env::current_exe().unwrap())
                .args([
                    "--exact",
                    "sql::packed_file::managed_tests::publication_interrupt_child",
                ])
                .env("EMDA_MANAGED_INTERRUPT_PATH", &path)
                .env("EMDA_MANAGED_INTERRUPT_PHASE", phase)
                .output()
                .unwrap();
            assert_eq!(child.status.code(), Some(73));
            assert_eq!(load_managed(&path, &key).unwrap().unwrap().0.end, end);
            crate::cleanup_abandoned_staging(root.path()).unwrap();
            assert_eq!(load_managed(&path, &key).unwrap().unwrap().0.end, end);
        }
    }

    #[test]
    fn publication_interrupt_child() {
        let Some(path) = std::env::var_os("EMDA_MANAGED_INTERRUPT_PATH") else {
            return;
        };
        let path = std::path::PathBuf::from(path);
        let phase = std::env::var("EMDA_MANAGED_INTERRUPT_PHASE").unwrap();
        let key = [53; 32];
        let (_, _, old) = load_managed(&path, &key).unwrap().unwrap();
        publish_managed_with(
            &path,
            &key,
            Some(old),
            &Binding {
                end: 64,
                hash: [2; 32],
            },
            &empty(),
            |_| {
                if phase == "before" {
                    std::process::exit(73);
                }
                Ok(())
            },
            |_| std::process::exit(73),
        )
        .unwrap();
    }
}
