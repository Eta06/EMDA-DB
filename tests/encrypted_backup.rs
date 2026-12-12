#![cfg(feature = "encrypted-backup")]

use database_engine::{FullLogBackupLimits, FullLogRestoreLimits, Store};
use std::fs;

#[test]
fn encrypted_segments_resume_from_the_durable_archive_and_reject_a_wrong_base() {
    use database_engine::{BatchOperation, apply_encrypted_log_segment};

    let root = tempfile::tempdir().unwrap();
    let source = Store::open(root.path().join("source")).unwrap();
    let other = Store::open(root.path().join("other")).unwrap();
    let base = root.path().join("base");
    let wrong = root.path().join("wrong");
    let delta = root.path().join("delta");
    let next = root.path().join("next");
    let latest = root.path().join("latest");
    let key = [51; 32];
    source.put(b"key1", &vec![123; 96 * 1024]).unwrap();
    other.put(b"key1", &vec![24; 96 * 1024]).unwrap();
    source
        .backup_encrypted_detailed(&base, &key, Default::default())
        .unwrap();
    other
        .backup_encrypted_detailed(&wrong, &key, Default::default())
        .unwrap();
    let boundary = Store::verify_encrypted_backup(&base, &key, u64::MAX).unwrap();
    assert_eq!(
        boundary,
        Store::verify_encrypted_backup(&wrong, &key, u64::MAX).unwrap()
    );
    source
        .write_batch(&[
            BatchOperation::Put {
                key: b"second",
                value: b"acknowledged",
            },
            BatchOperation::Put {
                key: b"partner",
                value: b"also acknowledged",
            },
        ])
        .unwrap();
    let limits = FullLogBackupLimits {
        max_file_bytes: Some(1 << 20),
        max_log_scan_bytes: Some(1 << 20),
    };
    assert!(
        source
            .export_encrypted_log_segment(boundary - 1, &delta, &key, limits)
            .is_err()
    );
    assert!(
        source
            .export_encrypted_log_segment(
                boundary,
                &delta,
                &key,
                FullLogBackupLimits {
                    max_file_bytes: Some(1),
                    ..limits
                }
            )
            .is_err()
    );
    assert!(!delta.exists());
    source
        .export_encrypted_log_segment(boundary, &delta, &key, limits)
        .unwrap();
    assert!(fs::metadata(&delta).unwrap().len() < 1024);
    assert!(apply_encrypted_log_segment(&wrong, &delta, &next, &key, limits).is_err());
    let broken = root.path().join("broken");
    let mut bytes = fs::read(&delta).unwrap();
    bytes[64] ^= 1;
    fs::write(&broken, bytes).unwrap();
    assert!(apply_encrypted_log_segment(&base, &broken, &next, &key, limits).is_err());
    assert!(!next.exists());
    apply_encrypted_log_segment(&base, &delta, &next, &key, limits).unwrap();
    assert!(apply_encrypted_log_segment(&next, &delta, &latest, &key, limits).is_err());
    let next_boundary = Store::verify_encrypted_backup(&next, &key, u64::MAX).unwrap();
    source.delete(b"key1").unwrap();
    let second = root.path().join("second-delta");
    source
        .export_encrypted_log_segment(next_boundary, &second, &key, limits)
        .unwrap();
    apply_encrypted_log_segment(&next, &second, &latest, &key, limits).unwrap();
    let destination = root.path().join("restored");
    Store::restore_native_encrypted_detailed(&latest, &destination, &key, &key, Default::default())
        .unwrap();
    let replica =
        Store::open_encrypted_with_limits(&destination, &key, Default::default()).unwrap();
    assert_eq!(replica.get(b"key1").unwrap(), None);
    assert_eq!(
        replica.get(b"second").unwrap().as_deref(),
        Some(b"acknowledged".as_slice())
    );
    assert_eq!(
        replica.get(b"partner").unwrap().as_deref(),
        Some(b"also acknowledged".as_slice())
    );
}

#[test]
fn project_archive_restores_both_stores_and_refuses_mixed_or_partial_publication() {
    use database_engine::{
        DocumentDatabase, SqlDatabase, SqlOutcome, SqlValue, backup_encrypted_project,
        capture_encrypted_project_checkpoint, restore_encrypted_project,
        restore_encrypted_project_at,
    };
    use serde_json::json;

    let root = tempfile::tempdir().unwrap();
    let source = root.path().join("project");
    let archive = root.path().join("archive");
    let restored = root.path().join("restored");
    fs::create_dir(&source).unwrap();
    let key = [73; 32];
    let store_key = [74; 32];
    let data = Store::open(source.join("data")).unwrap();
    data.put(b"kv", b"value").unwrap();
    let docs = DocumentDatabase::new(&data);
    docs.create_collection("people", Default::default())
        .unwrap();
    docs.insert("people", "ada", &json!({"name":"Ada"}))
        .unwrap();
    drop(data);
    let sql = Store::open(source.join("sql")).unwrap();
    let db = SqlDatabase::new(DocumentDatabase::new(&sql));
    db.execute("CREATE TABLE sample (id INT PRIMARY KEY, n INT)", &[])
        .unwrap();
    db.execute("INSERT INTO sample VALUES (1, 42)", &[])
        .unwrap();
    assert!(backup_encrypted_project(&source, &archive, &key, None, Default::default()).is_err());
    assert!(!archive.exists());
    drop(sql);
    backup_encrypted_project(&source, &archive, &key, None, Default::default()).unwrap();
    let live_checkpoint = root.path().join("live-checkpoint");
    fs::create_dir(&live_checkpoint).unwrap();
    {
        let data = Store::open(source.join("data")).unwrap();
        let sql = Store::open(source.join("sql")).unwrap();
        assert!(capture_encrypted_project_checkpoint(&data, &data, &key, u64::MAX).is_err());
        assert!(capture_encrypted_project_checkpoint(&data, &sql, &key, 1).is_err());
        let captured = capture_encrypted_project_checkpoint(&data, &sql, &key, 1 << 20).unwrap();
        assert_eq!(
            captured.as_slice(),
            fs::read(archive.join("manifest")).unwrap()
        );
        fs::write(live_checkpoint.join("manifest"), captured).unwrap();
    }

    let restore =
        |key| restore_encrypted_project(&archive, &restored, key, &store_key, Default::default());
    assert!(restore(&[0; 32]).is_err());
    let sql_archive = archive.join("sql.emda");
    let original_sql = fs::read(&sql_archive).unwrap();
    fs::copy(archive.join("data.emda"), &sql_archive).unwrap();
    assert!(restore(&key).is_err());
    let mut corrupted = original_sql.clone();
    corrupted[65] ^= 1;
    fs::write(&sql_archive, corrupted).unwrap();
    assert!(restore(&key).is_err());
    assert!(!restored.exists());
    fs::write(&sql_archive, original_sql).unwrap();
    restore(&key).unwrap();
    assert!(restore(&key).is_err());
    let data =
        Store::open_encrypted_with_limits(restored.join("data"), &store_key, Default::default())
            .unwrap();
    let sql =
        Store::open_encrypted_with_limits(restored.join("sql"), &store_key, Default::default())
            .unwrap();
    assert_eq!(
        data.get(b"kv").unwrap().as_deref(),
        Some(b"value".as_slice())
    );
    assert_eq!(
        DocumentDatabase::new(&data).get("people", "ada").unwrap(),
        Some(json!({"name":"Ada"}))
    );
    let outcome = SqlDatabase::new(DocumentDatabase::new(&sql))
        .execute("SELECT n FROM sample", &[])
        .unwrap();
    assert!(
        matches!(outcome, SqlOutcome::Rows { rows, .. } if rows == vec![vec![SqlValue::Integer(42)]])
    );

    let later = root.path().join("later");
    Store::open(source.join("data"))
        .unwrap()
        .put(b"kv", b"later")
        .unwrap();
    let sql = Store::open(source.join("sql")).unwrap();
    SqlDatabase::new(DocumentDatabase::new(&sql))
        .execute("UPDATE sample SET n = 99 WHERE id = 1", &[])
        .unwrap();
    drop(sql);
    backup_encrypted_project(&source, &later, &key, None, Default::default()).unwrap();

    let recovered_at = root.path().join("recovered-at");
    let restore_at = |checkpoint| {
        restore_encrypted_project_at(
            &later,
            checkpoint,
            &recovered_at,
            &key,
            &store_key,
            Default::default(),
        )
    };
    fs::rename(source.join("sql"), source.join("original-sql")).unwrap();
    drop(Store::open(source.join("sql")).unwrap());
    let wrong = root.path().join("wrong");
    backup_encrypted_project(&source, &wrong, &key, None, Default::default()).unwrap();
    assert!(restore_at(&wrong).is_err());
    assert!(!recovered_at.exists());
    use std::os::unix::fs::PermissionsExt;
    use std::process::Command;
    let archive_key_path = root.path().join("archive-key");
    let store_key_path = root.path().join("store-key");
    for (path, key) in [(&archive_key_path, key), (&store_key_path, store_key)] {
        fs::write(path, key).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
    }
    let result = Command::new(env!("CARGO_BIN_EXE_emda-server"))
        .arg("encrypted-project-checkpoint-info")
        .args([&live_checkpoint, &archive_key_path])
        .output()
        .unwrap();
    assert!(result.status.success(), "{result:?}");
    let info: serde_json::Value = serde_json::from_slice(&result.stdout).unwrap();
    for (member, field) in [("data", "data_log_bytes"), ("sql", "sql_log_bytes")] {
        assert_eq!(
            info[field].as_u64().unwrap(),
            Store::verify_encrypted_backup(archive.join(format!("{member}.emda")), &key, 1 << 20)
                .unwrap(),
        );
    }
    let result = Command::new(env!("CARGO_BIN_EXE_emda-server"))
        .arg("encrypted-project-restore-at")
        .args([
            &later,
            &archive,
            &recovered_at,
            &archive_key_path,
            &store_key_path,
        ])
        .args(["1048576", "1048576"])
        .output()
        .unwrap();
    assert!(result.status.success(), "{result:?}");
    let from_replicas = root.path().join("from-replicas");
    fs::hard_link(later.join("data.emda"), live_checkpoint.join("data.emda")).unwrap();
    fs::hard_link(later.join("sql.emda"), live_checkpoint.join("sql.emda")).unwrap();
    let verify = |cap| {
        Command::new(env!("CARGO_BIN_EXE_emda-server"))
            .arg("encrypted-project-checkpoint-verify")
            .args([&live_checkpoint, &archive_key_path])
            .arg(cap)
            .output()
            .unwrap()
    };
    assert!(!verify("1").status.success());
    let result = verify("1048576");
    assert!(result.status.success(), "{result:?}");
    fs::remove_file(live_checkpoint.join("sql.emda")).unwrap();
    fs::hard_link(later.join("data.emda"), live_checkpoint.join("sql.emda")).unwrap();
    assert!(!verify("1048576").status.success());
    let result = Command::new(env!("CARGO_BIN_EXE_emda-server"))
        .arg("encrypted-project-replica-restore-at")
        .args([
            &later.join("data.emda"),
            &later.join("sql.emda"),
            &live_checkpoint,
            &from_replicas,
            &archive_key_path,
            &store_key_path,
        ])
        .args(["1048576", "1048576"])
        .output()
        .unwrap();
    assert!(result.status.success(), "{result:?}");
    let follower = Store::open_encrypted_with_limits(
        from_replicas.join("data"),
        &store_key,
        Default::default(),
    )
    .unwrap();
    assert_eq!(
        follower.get(b"kv").unwrap().as_deref(),
        Some(b"value".as_slice())
    );
    let data = Store::open_encrypted_with_limits(
        recovered_at.join("data"),
        &store_key,
        Default::default(),
    )
    .unwrap();
    assert_eq!(
        data.get(b"kv").unwrap().as_deref(),
        Some(b"value".as_slice())
    );
    let sql =
        Store::open_encrypted_with_limits(recovered_at.join("sql"), &store_key, Default::default())
            .unwrap();
    let outcome = SqlDatabase::new(DocumentDatabase::new(&sql))
        .execute("SELECT n FROM sample", &[])
        .unwrap();
    assert!(
        matches!(outcome, SqlOutcome::Rows { rows, .. } if rows == vec![vec![SqlValue::Integer(42)]])
    );
}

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
    assert_eq!(
        Store::verify_encrypted_backup(&archive, &key, log_bytes).unwrap(),
        log_bytes
    );
    assert!(Store::verify_encrypted_backup(&archive, &key, log_bytes - 1).is_err());
    assert!(Store::verify_encrypted_backup(&archive, &[0; 32], log_bytes).is_err());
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
    assert_eq!(restored.get(b"private-key").unwrap(), Some(value.clone()));
    assert_eq!(restored.get(b"deleted").unwrap(), None);
    let migrated = root.path().join("native-restored");
    Store::restore_native_encrypted_detailed(
        &archive,
        &migrated,
        &key,
        &[99; 32],
        Default::default(),
    )
    .unwrap();
    let migrated_store =
        Store::open_encrypted_with_limits(&migrated, &[99; 32], Default::default()).unwrap();
    assert_eq!(migrated_store.get(b"private-key").unwrap(), Some(value));
    assert!(
        fs::read(migrated.join("records.log"))
            .unwrap()
            .starts_with(b"EMDALAE1")
    );

    let corrupt = root.path().join("corrupt");
    let rejected = root.path().join("rejected");
    for offset in [9, 49, 75, bytes.len() - 1] {
        let mut changed = bytes.clone();
        changed[offset] ^= 1;
        fs::write(&corrupt, changed).unwrap();
        assert!(Store::verify_encrypted_backup(&corrupt, &key, log_bytes).is_err());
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

#[test]
fn encrypted_restore_at_verifies_the_whole_archive_and_requires_a_record_boundary() {
    use database_engine::BatchOperation;

    let root = tempfile::tempdir().unwrap();
    let source = root.path().join("source");
    let before = root.path().join("before");
    let full = root.path().join("full");
    let output = root.path().join("restored");
    let archive_key = [71; 32];
    let store_key = [72; 32];
    let store = Store::open(&source).unwrap();
    store.put(b"prior", b"acknowledged").unwrap();
    store
        .backup_encrypted_detailed(&before, &archive_key, Default::default())
        .unwrap();
    let end = Store::verify_encrypted_backup(&before, &archive_key, u64::MAX).unwrap();
    store
        .write_batch(&[
            BatchOperation::Put {
                key: b"prior",
                value: b"updated",
            },
            BatchOperation::Put {
                key: b"later",
                value: &vec![0x61; 128 * 1024],
            },
        ])
        .unwrap();
    store
        .backup_encrypted_detailed(&full, &archive_key, Default::default())
        .unwrap();
    let full_len = Store::verify_encrypted_backup(&full, &archive_key, u64::MAX).unwrap();
    let restore = |archive: &std::path::Path, boundary, scan_limit| {
        Store::restore_native_encrypted_at(
            archive,
            &output,
            &archive_key,
            &store_key,
            boundary,
            FullLogRestoreLimits {
                max_log_bytes: Some(boundary),
                max_log_scan_bytes: scan_limit,
            },
        )
    };
    assert!(restore(&full, end, Some(full_len + 3 * end - 1)).is_err());
    assert!(restore(&full, full_len - 1, None).is_err());
    assert!(restore(&full, full_len + 1, None).is_err());
    let corrupt = root.path().join("corrupt");
    let mut bytes = fs::read(&full).unwrap();
    let offset = bytes.len() - 49;
    bytes[offset] ^= 1;
    fs::write(&corrupt, bytes).unwrap();
    assert!(restore(&corrupt, end, None).is_err());
    assert!(!output.exists());
    restore(&full, end, Some(full_len + 3 * end)).unwrap();
    let restored =
        Store::open_encrypted_with_limits(&output, &store_key, Default::default()).unwrap();
    assert_eq!(
        restored.get(b"prior").unwrap(),
        Some(b"acknowledged".to_vec())
    );
    assert_eq!(restored.get(b"later").unwrap(), None);
    restored.put(b"new", b"after recovery").unwrap();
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
    let run =
        |action, source: &std::path::Path, destination: &std::path::Path, options: &[&str]| {
            Command::new(env!("CARGO_BIN_EXE_emda-server"))
                .arg(action)
                .arg(source)
                .arg(destination)
                .arg(&key)
                .args(options)
                .output()
                .unwrap()
        };
    assert!(
        !run("encrypted-backup", &source, &archive, &[])
            .status
            .success()
    );
    assert!(!archive.exists());
    fs::set_permissions(&key, fs::Permissions::from_mode(0o600)).unwrap();
    for options in [["--max-file-bytes", "1"], ["--max-log-scan-bytes", "1"]] {
        assert!(
            !run("encrypted-backup", &source, &archive, &options)
                .status
                .success()
        );
        assert!(!archive.exists());
    }
    let backed_up = run(
        "encrypted-backup",
        &source,
        &archive,
        &["--max-file-bytes", "65536"],
    );
    assert!(backed_up.status.success(), "{:?}", backed_up);
    let verified = Command::new(env!("CARGO_BIN_EXE_emda-server"))
        .arg("encrypted-verify")
        .arg(&archive)
        .arg(&key)
        .arg("65536")
        .output()
        .unwrap();
    assert!(verified.status.success(), "{verified:?}");
    let report: serde_json::Value = serde_json::from_slice(&verified.stdout).unwrap();
    assert_eq!(
        report["verified_log_bytes"].as_u64(),
        Some(fs::metadata(source.join("records.log")).unwrap().len())
    );
    let checkpoint = root.path().join("archive.checkpoint");
    let exported = run("encrypted-checkpoint", &source, &checkpoint, &[]);
    assert!(exported.status.success(), "{exported:?}");
    let digest = String::from_utf8(exported.stdout).unwrap();
    assert_eq!(digest.trim().len(), 64);
    assert!(fs::read(&checkpoint).unwrap().starts_with(b"EMDACPE1"));
    for options in [["--max-log-bytes", "1"], ["--max-log-scan-bytes", "1"]] {
        assert!(
            !run("encrypted-restore", &archive, &destination, &options)
                .status
                .success()
        );
        assert!(!destination.exists());
    }
    let restored = run(
        "encrypted-restore",
        &archive,
        &destination,
        &["--max-log-bytes", "65536"],
    );
    assert!(restored.status.success(), "{:?}", restored);
    assert_eq!(
        Store::open(&destination).unwrap().get(b"probe").unwrap(),
        Some(b"value".to_vec())
    );
    let encrypted_destination = root.path().join("restored-at");
    let log_end = report["verified_log_bytes"].as_u64().unwrap();
    let restored_at = Command::new(env!("CARGO_BIN_EXE_emda-server"))
        .arg("encrypted-restore-at")
        .arg(&archive)
        .arg(&encrypted_destination)
        .arg(&key)
        .arg(&key)
        .arg(log_end.to_string())
        .arg((4 * log_end).to_string())
        .output()
        .unwrap();
    assert!(restored_at.status.success(), "{restored_at:?}");
    let reopened =
        Store::open_encrypted_with_limits(&encrypted_destination, &[62; 32], Default::default())
            .unwrap();
    assert_eq!(reopened.get(b"probe").unwrap(), Some(b"value".to_vec()));
}

#[test]
fn native_encrypted_store_preserves_transactions_and_rejects_plain_opens_and_exports() {
    use database_engine::{BatchOperation, StoreRecoveryLimits};

    let root = tempfile::tempdir().unwrap();
    let source = root.path().join("native");
    let key = [41; 32];
    let store =
        Store::open_encrypted_with_limits(&source, &key, StoreRecoveryLimits::default()).unwrap();
    let value = b"native private marker".repeat(6000);
    store
        .write_batch(&[
            BatchOperation::Put {
                key: b"confidential-key",
                value: &value,
            },
            BatchOperation::Put {
                key: b"companion",
                value: b"companion-value",
            },
        ])
        .unwrap();
    assert_eq!(store.get(b"confidential-key").unwrap(), Some(value.clone()));
    let reject = root.path().join("rejected");
    assert!(store.backup(&reject).is_err());
    assert!(store.checkpoint_to(&reject).is_err());
    assert!(store.compact_to(&reject).is_err());
    assert!(!reject.exists());
    let archive = root.path().join("archive");
    store
        .backup_encrypted_detailed(&archive, &[22; 32], Default::default())
        .unwrap();

    drop(store);
    let log_path = source.join("records.log");
    let witness_path = source.join("commit.state");
    let log = fs::read(&log_path).unwrap();
    let witness = fs::read(&witness_path).unwrap();
    assert!(log.starts_with(b"EMDALAE1"));
    assert!(
        !log.windows(b"confidential-key".len())
            .any(|window| window == b"confidential-key")
    );
    assert!(
        !log.windows(b"native private marker".len())
            .any(|window| window == b"native private marker")
    );
    assert!(!witness.starts_with(b"EMDAWIT2"));
    assert!(Store::open(&source).is_err());
    assert!(Store::discard_incomplete_tail(&source).is_err());
    assert!(Store::open_encrypted_with_limits(&source, &[9; 32], Default::default()).is_err());
    assert_eq!(fs::read(&log_path).unwrap(), log);
    assert_eq!(fs::read(&witness_path).unwrap(), witness);
    {
        let reopened =
            Store::open_encrypted_with_limits(&source, &key, Default::default()).unwrap();
        assert_eq!(
            reopened.get(b"confidential-key").unwrap(),
            Some(value.clone())
        );
        assert_eq!(
            reopened.get(b"companion").unwrap(),
            Some(b"companion-value".to_vec())
        );
    }
    let restored = root.path().join("restored");
    Store::restore_encrypted_detailed(&archive, &restored, &[22; 32], Default::default()).unwrap();
    assert_eq!(
        Store::open(&restored)
            .unwrap()
            .get(b"confidential-key")
            .unwrap(),
        Some(value)
    );

    for (path, data, offset) in [
        (&log_path, &log, log.len() - 1),
        (&witness_path, &witness, 35),
    ] {
        let mut corrupted = data.clone();
        corrupted[offset] ^= 1;
        fs::write(path, corrupted).unwrap();
        assert!(Store::open_encrypted_with_limits(&source, &key, Default::default()).is_err());
        fs::write(path, data).unwrap();
    }
    fs::write(&log_path, &log[..log.len() - 1]).unwrap();
    assert!(Store::open_encrypted_with_limits(&source, &key, Default::default()).is_err());
    assert_eq!(fs::read(&witness_path).unwrap(), witness);
}

#[test]
fn native_encrypted_kill_child() {
    let Some(path) = std::env::var_os("EMDA_TEST_NATIVE_ENCRYPTED_CUT") else {
        return;
    };
    let store = Store::open_encrypted_with_limits(path, &[57; 32], Default::default()).unwrap();
    store
        .put(b"written-before-kill", &vec![29; 160_000])
        .unwrap();
    println!("NATIVE_ACKNOWLEDGED");
    loop {
        std::thread::park();
    }
}

#[test]
fn native_encrypted_acknowledgement_survives_process_kill() {
    use std::io::{BufRead, BufReader};
    use std::process::{Command, Stdio};
    use std::sync::mpsc;
    use std::time::Duration;

    let root = tempfile::tempdir().unwrap();
    let source = root.path().join("native");
    let mut child = Command::new(std::env::current_exe().unwrap())
        .args(["--exact", "native_encrypted_kill_child", "--nocapture"])
        .env("EMDA_TEST_NATIVE_ENCRYPTED_CUT", &source)
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let stdout = child.stdout.take().unwrap();
    let (ready, received) = mpsc::channel();
    let reader = std::thread::spawn(move || {
        for line in BufReader::new(stdout).lines().map_while(Result::ok) {
            if line == "NATIVE_ACKNOWLEDGED" {
                let _ = ready.send(());
            }
        }
    });
    let acknowledged = received.recv_timeout(Duration::from_secs(15)).is_ok();
    let kill = child.kill();
    let status = child.wait().unwrap();
    reader.join().unwrap();
    assert!(acknowledged && kill.is_ok() && !status.success());
    let reopened =
        Store::open_encrypted_with_limits(&source, &[57; 32], Default::default()).unwrap();
    assert_eq!(
        reopened.get(b"written-before-kill").unwrap(),
        Some(vec![29; 160_000])
    );
}

#[test]
fn encrypted_checkpoints_hide_keys_and_recover_a_witnessed_suffix() {
    let root = tempfile::tempdir().unwrap();
    let checkpoint_key = [67; 32];
    let live_key = [17; 32];
    for native in [false, true] {
        let dir = root.path().join(if native { "native" } else { "ordinary" });
        let checkpoint = root.path().join(if native {
            "native.checkpoint"
        } else {
            "ordinary.checkpoint"
        });
        let store = if native {
            Store::open_encrypted_with_limits(&dir, &live_key, Default::default()).unwrap()
        } else {
            Store::open(&dir).unwrap()
        };
        for n in 0..230 {
            let key = format!("confidential-index-{n:03}-{}", "a".repeat(300));
            store.put(key.as_bytes(), b"initial").unwrap();
        }
        store.put(b"deleted-after-checkpoint", b"initial").unwrap();
        let digest = store
            .checkpoint_encrypted_detailed(&checkpoint, &checkpoint_key)
            .unwrap();
        assert!(
            store
                .checkpoint_encrypted_detailed(&checkpoint, &checkpoint_key)
                .is_err()
        );
        store.delete(b"deleted-after-checkpoint").unwrap();
        store.put(b"written-after-checkpoint", b"new").unwrap();
        drop(store);

        let encrypted = std::fs::read(&checkpoint).unwrap();
        let marker = b"confidential-index";
        assert!(!encrypted.windows(marker.len()).any(|part| part == marker));
        if !native {
            assert!(Store::open_with_checkpoint(&dir, &checkpoint, &digest).is_err());
        }
        let key = native.then_some(&live_key);
        let open = |digest: &[u8; 32], index_key: &[u8; 32]| {
            Store::open_with_encrypted_checkpoint(&dir, &checkpoint, digest, index_key, key)
        };
        assert!(open(&digest, &[1; 32]).is_err());
        assert!(open(&[0; 32], &checkpoint_key).is_err());
        let reopened = open(&digest, &checkpoint_key).unwrap();
        assert_eq!(
            reopened.get(b"written-after-checkpoint").unwrap(),
            Some(b"new".to_vec())
        );
        assert_eq!(reopened.get(b"deleted-after-checkpoint").unwrap(), None);
        let key = format!("confidential-index-229-{}", "a".repeat(300));
        assert_eq!(
            reopened.get(key.as_bytes()).unwrap(),
            Some(b"initial".to_vec())
        );
        drop(reopened);
        let mut changed = encrypted;
        let last = changed.len() - 1;
        changed[last] ^= 1;
        std::fs::write(&checkpoint, changed).unwrap();
        assert!(open(&digest, &checkpoint_key).is_err());
    }
}

#[test]
fn portable_restore_renews_identity_and_verifies_the_entire_archive() {
    let root = tempfile::tempdir().unwrap();
    let source = root.path().join("source");
    let archive = root.path().join("archive");
    let dest = root.path().join("portable");
    let key = [55; 32];
    let store = Store::open(&source).unwrap();
    let value = vec![0xf3; 150_000];
    store.put(b"k", &value).unwrap();
    store.put(b"old", b"value").unwrap();
    store.delete(b"old").unwrap();
    store
        .backup_encrypted_detailed(&archive, &key, Default::default())
        .unwrap();
    let bytes = fs::read(source.join("records.log")).unwrap();
    let size = bytes.len() as u64;
    let restore = |file: &std::path::Path, limit, scan| {
        Store::restore_encrypted_as_v2_detailed(
            file,
            &dest,
            &key,
            FullLogRestoreLimits {
                max_log_bytes: Some(limit),
                max_log_scan_bytes: Some(scan),
            },
        )
    };
    assert!(restore(&archive, size - 1, size * 3).is_err());
    assert!(restore(&archive, size, size * 3 - 1).is_err());
    let corrupt = root.path().join("corrupt");
    let mut damaged = fs::read(&archive).unwrap();
    let last = damaged.len() - 1;
    damaged[last] ^= 1;
    fs::write(&corrupt, damaged).unwrap();
    assert!(restore(&corrupt, size, size * 3).is_err());
    assert!(!dest.exists());
    restore(&archive, size, size * 3).unwrap();
    assert!(restore(&archive, size, size * 3).is_err());
    let copy = fs::read(dest.join("records.log")).unwrap();
    assert_eq!(&copy[..8], b"EMDALOG2");
    assert_ne!(&copy[8..24], &bytes[8..24]);
    assert_eq!(&copy[28..], &bytes[28..]);
    let reopened = Store::open(&dest).unwrap();
    assert_eq!(reopened.get(b"k").unwrap(), Some(value));
    assert_eq!(reopened.get(b"old").unwrap(), None);
    reopened.put(b"new", b"ok").unwrap();
    drop(reopened);
    assert_eq!(
        Store::open(&dest).unwrap().get(b"new").unwrap(),
        Some(b"ok".to_vec())
    );
}
