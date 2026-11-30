#![cfg(target_os = "linux")]

use database_engine::{BatchOperation, MutationFailure, Store};
use std::fs;
use std::io::ErrorKind;
use std::sync::Barrier;
use std::thread;

const RECORDS: &str = "records.preallocated";
const BOUNDARY: &str = "commit.boundary";

#[test]
fn concurrent_writes_share_the_log_ceiling_and_reopen_exactly() {
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("kv");
    let limit = 28 + 3 * 93;
    let store = Store::open_preallocated(&path, 64, limit).unwrap();
    let gate = Barrier::new(8);
    let accepted = thread::scope(|scope| {
        let threads: Vec<_> = (0u64..8)
            .map(|id| {
                let store = &store;
                let gate = &gate;
                scope.spawn(move || {
                    gate.wait();
                    match store.put_detailed(&id.to_be_bytes(), &[id as u8; 64]) {
                        Ok(()) => Some(id),
                        Err(MutationFailure::Rejected(_)) => None,
                        Err(error) => panic!("unexpected write outcome: {error}"),
                    }
                })
            })
            .collect();
        threads
            .into_iter()
            .filter_map(|worker| worker.join().unwrap())
            .collect::<Vec<_>>()
    });
    assert_eq!(accepted.len(), 3);
    assert_eq!(fs::metadata(path.join(RECORDS)).unwrap().len(), limit);
    assert_eq!(store.scan(None, None, 8).unwrap().len(), 3);
    assert!(Store::open_preallocated(&path, 64, limit).is_err());
    drop(store);

    let reopened = Store::open_preallocated(&path, 28, limit).unwrap();
    for id in 0u64..8 {
        let expected = accepted.contains(&id).then(|| vec![id as u8; 64]);
        assert_eq!(reopened.get(&id.to_be_bytes()).unwrap(), expected);
    }
    assert!(matches!(
        reopened.put_detailed(b"new", b"value"),
        Err(MutationFailure::Rejected(_))
    ));
    drop(reopened);
    assert_eq!(
        Store::open_preallocated(&path, 28, limit - 1)
            .err()
            .unwrap()
            .kind(),
        ErrorKind::InvalidInput
    );
}

#[test]
fn reserved_bytes_are_charged_and_layouts_do_not_cross_open() {
    let root = tempfile::tempdir().unwrap();
    let alternate = root.path().join("preallocated");
    let regular = root.path().join("v3");
    drop(Store::open_preallocated(&alternate, 4096, 8192).unwrap());
    drop(Store::open(&regular).unwrap());
    assert_eq!(
        Store::open(&alternate).err().unwrap().kind(),
        ErrorKind::Unsupported
    );
    assert_eq!(
        Store::open_preallocated(&regular, 4096, 8192)
            .err()
            .unwrap()
            .kind(),
        ErrorKind::Unsupported
    );
    assert_eq!(
        Store::open_preallocated(&alternate, 28, 4095)
            .err()
            .unwrap()
            .kind(),
        ErrorKind::InvalidInput
    );
    assert!(!alternate.join("records.log").exists());
    assert!(!regular.join(RECORDS).exists());

    let orphan = root.path().join("orphan");
    fs::create_dir(&orphan).unwrap();
    fs::copy(alternate.join(RECORDS), orphan.join(RECORDS)).unwrap();
    assert_eq!(
        Store::open(&orphan).err().unwrap().kind(),
        ErrorKind::Unsupported
    );
    assert!(!orphan.join("records.log").exists());
}

#[test]
fn valid_earlier_records_are_rejected_with_the_latest_boundary() {
    use std::io::Write;

    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("kv");
    let records = path.join(RECORDS);
    let marker = path.join(BOUNDARY);
    let open = || Store::open_preallocated(&path, 4096, 4096);
    let store = open().unwrap();
    store.put(b"first", b"acknowledged").unwrap();
    let earlier_records = fs::read(&records).unwrap();
    let earlier_marker = fs::read(&marker).unwrap();
    store.put(b"second", b"acknowledged").unwrap();
    drop(store);
    let latest_marker = fs::read(&marker).unwrap();
    assert_ne!(earlier_marker, latest_marker);
    let latest_records = fs::read(&records).unwrap();
    assert_eq!(earlier_records.len(), latest_records.len());
    assert_ne!(earlier_records, latest_records);

    let mut file = fs::OpenOptions::new().write(true).open(&records).unwrap();
    file.write_all(&earlier_records).unwrap();
    file.sync_all().unwrap();
    drop(file);

    assert_eq!(open().err().unwrap().kind(), ErrorKind::InvalidData);
    assert_eq!(fs::read(&marker).unwrap(), latest_marker);
    assert_eq!(fs::read(&records).unwrap(), earlier_records);
}

#[test]
fn backup_and_compaction_export_a_grown_store_to_standard_layout() {
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("kv");
    let archive = root.path().join("backup");
    let restored = root.path().join("restored");
    let compacted = root.path().join("compacted");
    let store = Store::open_preallocated(&path, 128, 8192).unwrap();
    store.put(b"key", &[0; 2048]).unwrap();
    store
        .write_batch(&[
            BatchOperation::Put {
                key: b"key",
                value: b"new",
            },
            BatchOperation::Put {
                key: b"key2",
                value: b"fresh",
            },
        ])
        .unwrap();
    assert_eq!(fs::metadata(path.join(RECORDS)).unwrap().len(), 8192);
    store.backup(&archive).unwrap();
    Store::restore(&archive, &restored).unwrap();
    store.compact_to(&compacted).unwrap();
    for destination in [&restored, &compacted] {
        let copy = Store::open(destination).unwrap();
        assert_eq!(copy.get(b"key").unwrap().as_deref(), Some(&b"new"[..]));
        assert_eq!(copy.get(b"key2").unwrap().as_deref(), Some(&b"fresh"[..]));
        assert_eq!(copy.scan(None, None, 3).unwrap().len(), 2);
    }
    assert!(
        fs::metadata(compacted.join("records.log")).unwrap().len()
            < fs::metadata(restored.join("records.log")).unwrap().len()
    );

    drop(store);
    let file = fs::OpenOptions::new()
        .write(true)
        .open(path.join(RECORDS))
        .unwrap();
    file.set_len(28).unwrap();
    let boundary = fs::read(path.join(BOUNDARY)).unwrap();
    assert_eq!(
        Store::open_preallocated(&path, 28, 8192)
            .err()
            .unwrap()
            .kind(),
        ErrorKind::InvalidData
    );
    assert_eq!(fs::read(path.join(BOUNDARY)).unwrap(), boundary);
}

#[test]
fn complete_pending_batch_is_adopted_and_damaged_pending_batch_fails_closed() {
    use std::os::unix::fs::FileExt;

    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("kv");
    let log = path.join(RECORDS);
    let marker = path.join(BOUNDARY);
    let store = Store::open_preallocated(&path, 128, 8192).unwrap();
    store.put(b"a", b"old").unwrap();
    let old_boundary = fs::read(&marker).unwrap();
    store
        .write_batch(&[
            BatchOperation::Put {
                key: b"a",
                value: b"new",
            },
            BatchOperation::Put {
                key: b"b",
                value: &[5; 1024],
            },
        ])
        .unwrap();
    drop(store);
    let new_boundary = fs::read(&marker).unwrap();
    assert_ne!(old_boundary, new_boundary);

    fs::write(&marker, &old_boundary).unwrap();
    let reopened = Store::open_preallocated(&path, 128, 8192).unwrap();
    assert_eq!(reopened.get(b"a").unwrap().as_deref(), Some(&b"new"[..]));
    assert_eq!(reopened.get(b"b").unwrap().unwrap(), vec![5; 1024]);
    drop(reopened);
    assert_eq!(fs::read(&marker).unwrap(), new_boundary);

    fs::write(&marker, &old_boundary).unwrap();
    let end = u64::from_le_bytes(old_boundary[24..32].try_into().unwrap());
    let file = fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open(&log)
        .unwrap();
    let offset = end + 50;
    let mut byte = [0];
    file.read_exact_at(&mut byte, offset).unwrap();
    byte[0] ^= 1;
    file.write_all_at(&byte, offset).unwrap();
    let damaged = fs::read(&log).unwrap();
    assert_eq!(
        Store::open_preallocated(&path, 128, 8192)
            .err()
            .unwrap()
            .kind(),
        ErrorKind::InvalidData
    );
    assert_eq!(fs::read(&marker).unwrap(), old_boundary);
    assert_eq!(fs::read(&log).unwrap(), damaged);
}
