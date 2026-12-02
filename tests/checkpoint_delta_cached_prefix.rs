//! With `EMDA_PROBE_FOLD_CACHED_PREFIX`, a fold reuses the running prefix
//! hash instead of rereading the prefix, but the new base is still opened
//! and verified against the whole log: damage to the covered prefix after
//! open makes the fold fail rather than publish. One test per process,
//! because the probe is read once.
use database_engine::{CheckpointStore, MaintenanceOutcome, Store};
use std::io::{Seek, SeekFrom, Write};
use std::os::unix::fs::FileExt;

#[test]
fn a_cached_prefix_fold_still_refuses_a_damaged_prefix() {
    // SAFETY: set before any store is opened; this binary runs one test.
    unsafe { std::env::set_var("EMDA_PROBE_FOLD_CACHED_PREFIX", "1") };
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("store");
    let store = Store::open(&path).unwrap();
    for n in 0..200 {
        store.put(format!("k{n:05}").as_bytes(), b"base").unwrap();
    }
    let digest = store.checkpoint_to(root.path().join("initial")).unwrap();
    drop(store);
    CheckpointStore::open(&path, root.path().join("initial"), &digest)
        .unwrap()
        .rollover_managed(root.path().join("managed"))
        .unwrap();
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    for round in 0..3 {
        for n in 0..100 {
            store
                .put(format!("r{round}-{n:04}").as_bytes(), b"v")
                .unwrap();
        }
        store.publish_delta().unwrap();
    }
    // Healthy: the cached hash matches and the fold publishes.
    assert!(matches!(
        store.fold_deltas_into_base().unwrap(),
        MaintenanceOutcome::Folded { runs: 3, .. }
    ));
    for round in 3..6 {
        for n in 0..100 {
            store
                .put(format!("r{round}-{n:04}").as_bytes(), b"v")
                .unwrap();
        }
        store.publish_delta().unwrap();
    }
    // Damage a byte of the already covered prefix after open.
    let log = path.join("records.log");
    let mut byte = [0u8; 1];
    std::fs::File::open(&log)
        .unwrap()
        .read_exact_at(&mut byte, 300)
        .unwrap();
    let mut file = std::fs::OpenOptions::new().write(true).open(&log).unwrap();
    file.seek(SeekFrom::Start(300)).unwrap();
    file.write_all(&[byte[0] ^ 0xff]).unwrap();
    file.sync_all().unwrap();
    let error = store.fold_deltas_into_base().unwrap_err();
    assert_eq!(error.kind(), std::io::ErrorKind::InvalidData, "{error}");
    assert_eq!(store.delta_runs().unwrap(), 3, "nothing was folded");
    drop(store);
    assert!(CheckpointStore::open_managed_with_deltas(&path).is_err());
}
