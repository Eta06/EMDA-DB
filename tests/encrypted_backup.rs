#![cfg(feature = "encrypted-backup")]

use database_engine::{FullLogBackupLimits, FullLogRestoreLimits, Store};
use std::fs;

#[test]
fn encrypted_backup_round_trip_and_authentication_cover_multiple_frames() {
    let root = tempfile::tempdir().unwrap();
    let source = root.path().join("source");
    let archive = root.path().join("archive");
    let second = root.path().join("second");
    let restore = root.path().join("restore");
    let key = [31; 32];
    let marker = b"private fixture content across encrypted backup frames";
    let value = marker.repeat(4000);
    let store = Store::open(&source).unwrap();
    store.put(b"private-key", &value).unwrap();
    store.put(b"deleted", b"private historical value").unwrap();
    store.delete(b"deleted").unwrap();

    store
        .backup_encrypted_detailed(&archive, &key, Default::default())
        .unwrap();
    let bytes = fs::read(&archive).unwrap();
    assert!(!bytes.windows(marker.len()).any(|window| window == marker));
    assert!(
        !bytes
            .windows(b"private-key".len())
            .any(|window| window == b"private-key")
    );
    assert!(
        Store::restore_encrypted_detailed(&archive, &restore, &[17; 32], Default::default())
            .is_err()
    );
    assert!(!restore.exists());

    let written = bytes.len() as u64;
    assert!(
        store
            .backup_encrypted_detailed(
                &second,
                &key,
                FullLogBackupLimits {
                    max_file_bytes: Some(written - 1),
                    max_log_scan_bytes: None,
                }
            )
            .is_err()
    );
    assert!(!second.exists());
    store
        .backup_encrypted_detailed(
            &second,
            &key,
            FullLogBackupLimits {
                max_file_bytes: Some(written),
                max_log_scan_bytes: None,
            },
        )
        .unwrap();
    assert_ne!(fs::read(&second).unwrap(), bytes);
    assert!(
        store
            .backup_encrypted_detailed(&archive, &key, Default::default())
            .is_err()
    );
    assert_eq!(fs::read(&archive).unwrap(), bytes);

    let log_bytes = fs::metadata(source.join("records.log")).unwrap().len();
    assert!(
        Store::restore_encrypted_detailed(
            &archive,
            &restore,
            &key,
            FullLogRestoreLimits {
                max_log_bytes: Some(log_bytes - 1),
                max_log_scan_bytes: None,
            }
        )
        .is_err()
    );
    assert!(!restore.exists());
    Store::restore_encrypted_detailed(
        &archive,
        &restore,
        &key,
        FullLogRestoreLimits {
            max_log_bytes: Some(log_bytes),
            max_log_scan_bytes: Some(3 * log_bytes),
        },
    )
    .unwrap();
    let restored = Store::open(&restore).unwrap();
    assert_eq!(restored.get(b"private-key").unwrap(), Some(value));
    assert_eq!(restored.get(b"deleted").unwrap(), None);

    let corrupt = root.path().join("corrupt");
    let rejected = root.path().join("rejected");
    for offset in [9, 49, 75, bytes.len() - 1] {
        let mut changed = bytes.clone();
        changed[offset] ^= 1;
        fs::write(&corrupt, changed).unwrap();
        assert!(
            Store::restore_encrypted_detailed(&corrupt, &rejected, &key, Default::default())
                .is_err()
        );
        assert!(!rejected.exists());
    }
    let mut swapped = bytes.clone();
    let frame_size = 65536 + 16;
    let start = 64;
    let (first, second) = swapped[start..start + 2 * frame_size].split_at_mut(frame_size);
    first.swap_with_slice(second);
    fs::write(&corrupt, swapped).unwrap();
    assert!(
        Store::restore_encrypted_detailed(&corrupt, &rejected, &key, Default::default()).is_err()
    );
    fs::write(&corrupt, &bytes[..bytes.len() - 5]).unwrap();
    assert!(
        Store::restore_encrypted_detailed(&corrupt, &rejected, &key, Default::default()).is_err()
    );
    assert!(!rejected.exists());
}

#[cfg(feature = "server")]
#[test]
fn operator_commands_require_private_key_file_and_restore_an_actual_store() {
    use std::os::unix::fs::PermissionsExt;
    use std::process::Command;

    let root = tempfile::tempdir().unwrap();
    let source = root.path().join("source");
    let archive = root.path().join("archive");
    let destination = root.path().join("restored");
    let key = root.path().join("key");
    let store = Store::open(&source).unwrap();
    store.put(b"probe", b"value").unwrap();
    drop(store);
    fs::write(&key, [62_u8; 32]).unwrap();
    fs::set_permissions(&key, fs::Permissions::from_mode(0o644)).unwrap();
    let run = |action, source: &std::path::Path, destination: &std::path::Path| {
        Command::new(env!("CARGO_BIN_EXE_emda-server"))
            .arg(action)
            .arg(source)
            .arg(destination)
            .arg(&key)
            .output()
            .unwrap()
    };
    assert!(!run("encrypted-backup", &source, &archive).status.success());
    assert!(!archive.exists());
    fs::set_permissions(&key, fs::Permissions::from_mode(0o600)).unwrap();
    let backed_up = run("encrypted-backup", &source, &archive);
    assert!(backed_up.status.success(), "{:?}", backed_up);
    let restored = run("encrypted-restore", &archive, &destination);
    assert!(restored.status.success(), "{:?}", restored);
    assert_eq!(
        Store::open(&destination).unwrap().get(b"probe").unwrap(),
        Some(b"value".to_vec())
    );
}
