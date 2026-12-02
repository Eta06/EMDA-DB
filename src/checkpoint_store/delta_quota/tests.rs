use super::*;
use crate::{BatchOperation, Store};
use std::path::PathBuf;
use std::sync::Arc;

fn managed(root: &Path) -> PathBuf {
    let path = root.join("store");
    let store = Store::open(&path).unwrap();
    for n in 0..100 {
        store.put(format!("k{n:05}").as_bytes(), b"base").unwrap();
    }
    // The managed base lives inside the store directory, so it is counted.
    let digest = store.checkpoint_to(path.join("initial.emda-cp")).unwrap();
    drop(store);
    CheckpointStore::open(&path, path.join("initial.emda-cp"), &digest)
        .unwrap()
        .rollover_managed(path.join("managed.emda-cp"))
        .unwrap();
    std::fs::canonicalize(path).unwrap()
}

fn is_quota(error: &io::Error) -> bool {
    error.kind() == io::ErrorKind::StorageFull
        && error
            .get_ref()
            .is_some_and(|inner| inner.is::<DeltaQuotaExceeded>())
}

// Measured directly: before a limit is set, the store does not track files.
fn used(store: &CheckpointStore) -> u64 {
    store.log.len().unwrap() + file_bytes(&store.path, true).unwrap()
}

#[test]
fn an_append_beyond_the_quota_is_refused_before_it_is_written() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    store.set_delta_quota(Some(used(&store) + 10_000)).unwrap();
    let mut n = 0;
    let error = loop {
        match store.put(format!("q{n:06}").as_bytes(), &[1; 100]) {
            Ok(()) => n += 1,
            Err(error) => break error,
        }
    };
    assert!(is_quota(&error), "{error}");
    let log = store.log.len().unwrap();
    assert!(store.put(b"another", &[1; 100]).is_err());
    assert_eq!(store.log.len().unwrap(), log, "nothing appended");
    assert!(used(&store) <= store.delta_quota_status().unwrap().limit.unwrap());
    for i in 0..n {
        assert!(store.get(format!("q{i:06}").as_bytes()).unwrap().is_some());
    }
    // A deadline-bound point write reports the refusal as not submitted.
    match store.write_point_detailed_until(
        BatchOperation::Put {
            key: b"late",
            value: &[1; 100],
        },
        std::time::Instant::now() + std::time::Duration::from_secs(1),
    ) {
        Err(crate::MutationFailure::Rejected(error)) => assert!(is_quota(&error)),
        other => panic!("{other:?}"),
    }
}

#[test]
fn a_run_that_cannot_fit_is_refused_with_its_append() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    for i in 0..400u32 {
        store.put(format!("r{i:05}").as_bytes(), b"v").unwrap();
    }
    // Room for a few more appends but not for the overlay's run.
    store.set_delta_quota(Some(used(&store) + 2_000)).unwrap();
    let error = store.publish_delta().unwrap_err();
    assert!(is_quota(&error), "{error}");
    assert_eq!(store.delta_runs().unwrap(), 0);
    assert!(std::fs::read_dir(&path).unwrap().all(|entry| {
        !entry
            .unwrap()
            .file_name()
            .to_string_lossy()
            .ends_with(".emda-run")
    }));
    store.put(b"small", b"v").unwrap();
    store.set_delta_quota(None).unwrap();
    store.publish_delta().unwrap();
    assert_eq!(store.get(b"r00399").unwrap().unwrap(), b"v");
}

#[test]
fn concurrent_appends_and_maintenance_stay_within_the_quota() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = Arc::new(CheckpointStore::open_managed_with_deltas(&path).unwrap());
    let limit = used(&store) + 3 * 1024 * 1024;
    store.set_delta_quota(Some(limit)).unwrap();
    let worker = CheckpointStore::start_delta_maintenance_worker(&store).unwrap();
    let mut written = 0u32;
    let mut peak = 0u64;
    let refusal = 'outer: loop {
        let keys: Vec<_> = (written..written + 200)
            .map(|i| format!("c{i:07}").into_bytes())
            .collect();
        let ops: Vec<_> = keys
            .iter()
            .map(|key| BatchOperation::Put { key, value: key })
            .collect();
        match store.write_batch(&ops) {
            Ok(()) => written += 200,
            Err(error) => break 'outer error,
        }
        if written % 2_000 == 0 {
            let _ = store.publish_delta();
        }
        // Everything on disk, staged files included, stays within the limit.
        let on_disk = store.log.len().unwrap() + file_bytes(&path, true).unwrap();
        peak = peak.max(on_disk);
        assert!(on_disk <= limit, "{on_disk} > {limit}");
    };
    assert!(
        is_quota(&refusal) || refusal.kind() == io::ErrorKind::StorageFull,
        "{refusal}"
    );
    let status = worker.stop();
    assert!(written > 0 && peak > 0);
    eprintln!("written {written} keys, peak {peak} of {limit}, worker {status:?}");
    for i in (0..written).step_by(97) {
        let key = format!("c{i:07}").into_bytes();
        assert_eq!(store.get(&key).unwrap(), Some(key));
    }
}
