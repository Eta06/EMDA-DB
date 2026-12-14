//! Offline `rebuild-economy-data`: gives a plain `encrypted-restore` of an
//! economy log the managed checkpoint selection economy mode requires.

use super::{config_error, ensure_private_directory};
use database_engine::{BoundedFullRebuildLimits, CheckpointStore};
use rustix::fs::{Mode, OFlags};
use std::ffi::OsString;
use std::fs::{self, File};
use std::io;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

/// Exactly what a plain restore publishes.
const RESTORED_FILES: [&str; 3] = ["commit.state", "records.log", "store.lock"];

pub(crate) fn verify_plain_log(args: &[OsString]) -> io::Result<()> {
    let usage = || {
        config_error(
            "usage: emda-server verify-plain-log DATA_DIRECTORY MAX_LOG_BYTES [EXPECTED_SHA256]",
        )
    };
    let [directory, limit, rest @ ..] = args else {
        return Err(usage());
    };
    let expected = match rest {
        [] => None,
        [hex] => Some(
            hex.to_str()
                .and_then(super::protocol::from_hex_array::<32>)
                .ok_or_else(usage)?,
        ),
        _ => return Err(usage()),
    };
    let limit = limit
        .to_str()
        .filter(|s| s.bytes().all(|b| b.is_ascii_digit()))
        .and_then(|s| s.parse::<u64>().ok())
        .ok_or_else(usage)?;
    let directory: PathBuf = Path::new(directory).components().collect();
    ensure_private_directory(&directory)?;
    let (length, operations, digest) = database_engine::verify_plain_log(&directory, limit)?;
    if expected.is_some_and(|hash| hash != digest) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "records.log SHA-256 mismatch",
        ));
    }
    println!(
        "{}",
        serde_json::json!({
            "log_bytes": length, "operations": operations, "sha256": super::protocol::hex(&digest),
            "expected_sha256_checked": expected.is_some(),
        })
    );
    Ok(())
}

pub(crate) fn rebuild_economy_data(args: &[OsString]) -> io::Result<()> {
    let (directory, uuid) = match args {
        [directory] => (directory, None),
        [directory, flag, uuid] if flag == "--luks2-volume-uuid" => {
            let uuid = uuid
                .to_str()
                .filter(|u| super::valid_luks2_uuid(u))
                .ok_or_else(|| config_error("invalid LUKS2 UUID"))?;
            (directory, Some(uuid))
        }
        _ => {
            return Err(config_error(
                "usage: emda-server rebuild-economy-data DATA_DIRECTORY [--luks2-volume-uuid UUID]",
            ));
        }
    };
    // Dropping a trailing separator keeps a symlinked directory visible.
    let directory: PathBuf = Path::new(directory).components().collect();
    ensure_private_directory(&directory)?;
    let directory = fs::canonicalize(&directory)?;
    let device = uuid
        .map(|uuid| -> io::Result<u64> {
            let device = fs::metadata(&directory)?.dev();
            super::verify_luks2_device(device, uuid)?;
            Ok(device)
        })
        .transpose()?;
    let log_bytes = check_restored_store(&directory, device)?;
    // The engine takes the store lock again, replays and verifies the whole
    // log with disk spill, and refuses an existing destination.
    CheckpointStore::rebuild_restored_economy_data(
        &directory,
        BoundedFullRebuildLimits {
            // The log length bounds every operation, key and key byte, so
            // only the chunk and spill limits constrain resources.
            max_log_bytes: log_bytes,
            max_operations: log_bytes,
            max_live_keys: usize::try_from(log_bytes).unwrap_or(usize::MAX),
            max_live_key_bytes: log_bytes,
            max_chunk_keys: 4096,
            max_chunk_key_bytes: 1024 * 1024,
            max_spill_bytes: log_bytes.saturating_mul(8).saturating_add(1024 * 1024),
            max_merge_fan_in: 8,
        },
    )
    .map_err(|error| {
        io::Error::other(format!(
            "rebuild failed: {error}; keep the archive, discard this directory and restore again"
        ))
    })?;
    Ok(())
}

fn open_file(path: &Path) -> io::Result<File> {
    Ok(File::from(rustix::fs::open(
        path,
        OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
        Mode::empty(),
    )?))
}

/// Read-only admission of an offline, clean plain restore. Returns the log
/// length. Anything unexpected is refused; nothing is repaired or removed.
fn check_restored_store(directory: &Path, device: Option<u64>) -> io::Result<u64> {
    let refused = || {
        config_error(
            "directory must hold only the private, unlinked commit.state, records.log and \
             store.lock of a fresh plain encrypted-restore",
        )
    };
    let mut found = 0;
    for entry in fs::read_dir(directory)? {
        let entry = entry?;
        let info = fs::symlink_metadata(entry.path())?;
        if device.is_some_and(|expected| info.dev() != expected) {
            return Err(config_error("restored file is outside the LUKS2 device"));
        }
        if !RESTORED_FILES.iter().any(|name| entry.file_name() == *name)
            || !info.is_file()
            || info.nlink() != 1
            || info.uid() != rustix::process::geteuid().as_raw()
        {
            return Err(refused());
        }
        found += 1;
    }
    if found != RESTORED_FILES.len() {
        return Err(refused());
    }
    if database_engine::reclaim_marker_exists(directory)? {
        return Err(config_error(
            "a reclaim marker exists for this path; restore into a new directory",
        ));
    }
    let lock = open_file(&directory.join("store.lock"))?;
    fs2::FileExt::try_lock_exclusive(&lock).map_err(|error| {
        io::Error::new(
            error.kind(),
            format!("store is not offline; its lock is unavailable: {error}"),
        )
    })?;
    Ok(open_file(&directory.join("records.log"))?.metadata()?.len())
}

#[cfg(test)]
mod tests {
    use super::super::{
        EconomyOptions, create_private_directory, open_economy_data, prepare_economy_data,
    };
    use super::*;
    use database_engine::{BatchOperation, FullLogBackupLimits, FullLogRestoreLimits, Store};
    use std::collections::BTreeMap;
    use std::os::unix::fs::{PermissionsExt, symlink};

    const KEY: [u8; 32] = [7; 32];
    const OPTIONS: EconomyOptions = EconomyOptions {
        block_cache_bytes: None,
        group_commit: true,
        reserve: true,
        inline: false,
        point_reads: false,
        sql: false,
    };
    const QUOTA: u64 = 16 * 1024 * 1024;

    struct Fixture {
        root: tempfile::TempDir,
        archive: PathBuf,
    }

    fn key(index: usize) -> Vec<u8> {
        format!("Kkey-{index:05}").into_bytes()
    }

    /// An economy store with more keys than one rebuild chunk, a delta run,
    /// an overwrite and a delete, backed up to an encrypted archive.
    fn fixture() -> Fixture {
        let root = tempfile::tempdir().unwrap();
        fs::set_permissions(root.path(), fs::Permissions::from_mode(0o700)).unwrap();
        let source = root.path().join("source");
        create_private_directory(&source).unwrap();
        prepare_economy_data(&[source.clone().into_os_string()]).unwrap();
        let economy = open_economy_data(&source, QUOTA, OPTIONS).unwrap();
        let keys: Vec<_> = (0..5000).map(key).collect();
        for chunk in keys.chunks(500) {
            let batch: Vec<_> = chunk
                .iter()
                .map(|key| BatchOperation::Put { key, value: b"v" })
                .collect();
            economy.store.write_batch(&batch).unwrap();
        }
        economy.store.publish_delta().unwrap();
        economy.store.put(&key(1), b"replaced").unwrap();
        economy.store.delete(&key(2)).unwrap();
        drop(economy);
        let archive = root.path().join("economy.emda");
        Store::open(&source)
            .unwrap()
            .backup_encrypted_detailed(&archive, &KEY, FullLogBackupLimits::default())
            .unwrap();
        Fixture { root, archive }
    }

    impl Fixture {
        fn restore(&self, name: &str) -> PathBuf {
            let destination = self.root.path().join(name);
            Store::restore_encrypted_detailed(
                &self.archive,
                &destination,
                &KEY,
                FullLogRestoreLimits::default(),
            )
            .unwrap();
            destination
        }
    }

    fn rebuild(directory: &Path) -> io::Result<()> {
        rebuild_economy_data(&[directory.as_os_str().to_owned()])
    }

    fn contents(directory: &Path) -> BTreeMap<OsString, Option<Vec<u8>>> {
        fs::read_dir(directory)
            .unwrap()
            .map(|entry| {
                let entry = entry.unwrap();
                (entry.file_name(), fs::read(entry.path()).ok())
            })
            .collect()
    }

    #[track_caller]
    fn refused(directory: &Path) -> String {
        let before = contents(directory);
        let error = rebuild(directory).unwrap_err().to_string();
        assert_eq!(contents(directory), before, "changed after: {error}");
        error
    }

    #[test]
    fn rebuilt_restore_reopens_as_managed_delta_economy_data() {
        let fixture = fixture();
        let data = fixture.restore("data");
        assert!(open_economy_data(&data, QUOTA, OPTIONS).is_err());
        let restored = contents(&data);
        assert_eq!(restored.len(), RESTORED_FILES.len());
        rebuild(&data).unwrap();
        let rebuilt = contents(&data);
        for (name, bytes) in &restored {
            assert_eq!(&rebuilt[name], bytes, "{name:?} changed");
        }
        assert_eq!(rebuilt.len(), restored.len() + 2, "spill left behind");

        let economy = open_economy_data(&data, QUOTA, OPTIONS).unwrap();
        for index in [0, 3, 4095, 4096, 4999] {
            assert_eq!(economy.store.get(&key(index)).unwrap().unwrap(), b"v");
        }
        assert_eq!(economy.store.get(&key(1)).unwrap().unwrap(), b"replaced");
        assert_eq!(economy.store.get(&key(2)).unwrap(), None);
        economy.store.put(b"Kafter", b"delta").unwrap();
        economy.store.publish_delta().unwrap();
        drop(economy);
        let economy = open_economy_data(&data, QUOTA, OPTIONS).unwrap();
        assert!(economy.store.delta_runs().unwrap() >= 1);
        assert_eq!(economy.store.get(b"Kafter").unwrap().unwrap(), b"delta");
        assert_eq!(economy.store.get(&key(1)).unwrap().unwrap(), b"replaced");
        drop(economy);

        // An existing selection, here with a delta run, is never replaced.
        refused(&data);
    }

    #[test]
    fn rebuild_checks_volume_before_creating_checkpoint() {
        let fixture = fixture();
        let data = fixture.restore("guarded");
        let before = contents(&data);
        for (flag, uuid) in [
            ("--luks2-volume-uuid", "invalid"),
            (
                "--luks2-volume-uuid",
                "00000000-0000-0000-0000-000000000000",
            ),
            ("--unknown", "00000000-0000-0000-0000-000000000000"),
        ] {
            let error =
                rebuild_economy_data(&[data.as_os_str().to_owned(), flag.into(), uuid.into()])
                    .unwrap_err();
            assert!(error.to_string().to_lowercase().contains("luks2"));
            assert_eq!(contents(&data), before);
        }
        let dev = fs::metadata(&data).unwrap().dev();
        assert!(check_restored_store(&data, Some(dev.wrapping_add(1))).is_err());
        check_restored_store(&data, Some(dev)).unwrap();
        assert_eq!(contents(&data), before);
    }

    #[test]
    fn rebuild_refuses_anything_but_an_offline_clean_restore() {
        let fixture = fixture();
        for args in [vec![], vec![OsString::from("a"), OsString::from("b")]] {
            assert!(rebuild_economy_data(&args).is_err());
        }
        assert!(rebuild(&fixture.root.path().join("absent")).is_err());
        assert!(!fixture.root.path().join("absent").exists());
        let empty = fixture.root.path().join("empty");
        create_private_directory(&empty).unwrap();
        refused(&empty);

        for name in RESTORED_FILES {
            let data = fixture.restore(&format!("missing-{name}"));
            fs::remove_file(data.join(name)).unwrap();
            refused(&data);
        }

        for name in ["notes", "checkpoint.selection", "base.emda-cp"] {
            let data = fixture.restore(&format!("extra-{name}"));
            fs::write(data.join(name), b"unknown").unwrap();
            refused(&data);
        }
        let data = fixture.restore("subdirectory");
        create_private_directory(&data.join(".emda-stage-left")).unwrap();
        refused(&data);

        for (name, offset) in [("records.log", 200), ("commit.state", 34)] {
            let data = fixture.restore(&format!("corrupt-{name}"));
            let mut bytes = fs::read(data.join(name)).unwrap();
            bytes[offset] ^= 1;
            fs::write(data.join(name), bytes).unwrap();
            refused(&data);
        }

        let data = fixture.restore("truncated");
        let bytes = fs::read(data.join("records.log")).unwrap();
        fs::write(data.join("records.log"), &bytes[..bytes.len() - 1]).unwrap();
        refused(&data);

        // A complete record past the commit boundary is not adopted.
        let data = fixture.restore("unacknowledged-tail");
        // Append an encoded record without touching either the V2 file
        // witness or the V3 metadata witness.
        let donor = fixture.restore("donor");
        let log = donor.join("records.log");
        let offset = fs::metadata(&log).unwrap().len() as usize;
        Store::open(&donor).unwrap().put(b"Ktail", b"v").unwrap();
        let mut target = fs::OpenOptions::new()
            .append(true)
            .open(data.join("records.log"))
            .unwrap();
        std::io::Write::write_all(&mut target, &fs::read(log).unwrap()[offset..]).unwrap();
        drop(target);
        assert!(refused(&data).contains("commit boundary"));

        let data = fixture.restore("shared");
        fs::set_permissions(&data, fs::Permissions::from_mode(0o755)).unwrap();
        refused(&data);

        let data = fixture.restore("locked");
        let live = Store::open(&data).unwrap();
        assert!(refused(&data).contains("not offline"));
        drop(live);

        let data = fixture.restore("marked");
        fs::write(fixture.root.path().join("marked.emda-reclaim"), b"?").unwrap();
        refused(&data);

        let data = fixture.restore("real");
        let link = fixture.root.path().join("link");
        symlink(&data, &link).unwrap();
        refused(&link);
        let mut slash = link.into_os_string();
        slash.push("/");
        refused(Path::new(&slash));
        let outside = fixture.root.path().join("outside");
        fs::rename(data.join("records.log"), &outside).unwrap();
        symlink(&outside, data.join("records.log")).unwrap();
        refused(&data);
        fs::remove_file(data.join("records.log")).unwrap();
        fs::hard_link(&outside, data.join("records.log")).unwrap();
        refused(&data);

        let data = fixture.root.path().join("native");
        Store::restore_native_encrypted_detailed(
            &fixture.archive,
            &data,
            &KEY,
            &[9; 32],
            FullLogRestoreLimits::default(),
        )
        .unwrap();
        refused(&data);
    }
}
