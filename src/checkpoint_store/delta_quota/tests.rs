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

// A full quota is not relieved by deletes: a tombstone is another append
// that adds bytes, refused like a put once no room is left. Maintenance must
// first reserve its whole output, so a full store stays read-only until the
// limit is raised by the gap measured here. Even then a fold only replaces
// runs with a base; the log keeps every record, so delta mode has no step
// yet that returns a full store below its old limit.
#[test]
fn a_full_quota_refuses_tombstones_and_maintenance_until_it_is_raised() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    for run in 0..2u32 {
        let keys: Vec<_> = (0..500)
            .map(|i| format!("f{run}-{i:05}").into_bytes())
            .collect();
        let ops: Vec<_> = keys
            .iter()
            .map(|key| BatchOperation::Put {
                key,
                value: &[3; 200],
            })
            .collect();
        store.write_batch(&ops).unwrap();
        store.publish_delta().unwrap();
    }
    let limit = used(&store) + 8_000;
    store.set_delta_quota(Some(limit)).unwrap();
    let mut n = 0;
    let full = loop {
        match store.put(format!("x{n:05}").as_bytes(), &[1; 100]) {
            Ok(()) => n += 1,
            Err(error) => break error,
        }
    };
    assert!(is_quota(&full), "{full}");
    // Tombstones still fit in the remaining room, and each one adds bytes:
    // fill it with deletes of keys as long as the one deleted below.
    let mut tombstones = 0;
    let room_before = limit - used(&store);
    while store.delete(format!("y{tombstones:07}").as_bytes()).is_ok() {
        tombstones += 1;
    }
    assert!(tombstones > 0 && used(&store) > limit - room_before);
    let log = store.log.len().unwrap();

    // Deleting an existing key needs a tombstone append: refused.
    let tombstone = store.delete(b"f0-00000").unwrap_err();
    assert!(is_quota(&tombstone), "{tombstone}");
    assert_eq!(store.get(b"f0-00000").unwrap().unwrap(), vec![3; 200]);
    // Maintenance reserves its output first: refused before staging.
    let fold = store.fold_deltas_into_base().unwrap_err();
    assert!(is_quota(&fold), "{fold}");
    assert_eq!(store.log.len().unwrap(), log, "nothing appended");
    assert_eq!(store.delta_runs().unwrap(), 2);
    assert!(std::fs::read_dir(&path).unwrap().all(|entry| {
        !entry
            .unwrap()
            .file_name()
            .to_string_lossy()
            .contains(".emda-stage")
    }));
    // No orphan exists to clean up, so cleanup frees nothing.
    assert_eq!(
        store.cleanup_delta_orphans().unwrap(),
        store.delta_orphans().unwrap()
    );
    let before = used(&store);

    // The gap: raise the limit until the fold's reservation fits.
    let mut raised = limit;
    while store.fold_deltas_into_base().is_err() {
        raised += 1_024;
        store.set_delta_quota(Some(raised)).unwrap();
    }
    let after = used(&store);
    store.set_delta_quota(Some(limit)).unwrap();
    let reopened = store.put(b"after-fold", &[1; 100]);
    eprintln!(
        "full quota {limit}: {tombstones} tombstones added {room_before} - {} bytes of room; used {before}; fold needed limit {raised} (+{} bytes); \
         used after fold {after} ({} freed); append at the old limit: {}",
        limit - before,
        raised - limit,
        before as i64 - after as i64,
        if reopened.is_ok() {
            "admitted"
        } else {
            "refused"
        },
    );
    assert!(raised > limit);
    assert_eq!(store.delta_runs().unwrap(), 0);
    assert_eq!(store.get(b"f1-00499").unwrap().unwrap(), vec![3; 200]);
}

// Design probe for reclaim: the ordinary compacted copy refuses delta runs
// ("full checkpoint verification does not support delta runs yet"). After
// a fold leaves only the base and overlay, the copy holds exactly the live
// keys in a log sized by live data, not by history.
#[test]
fn a_compacted_copy_of_a_delta_store_keeps_only_live_records() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    for round in 0..4u32 {
        for i in 0..300u32 {
            let key = format!("c{i:04}");
            if (i + round) % 3 == 0 {
                store.delete(key.as_bytes()).unwrap();
            } else {
                store.put(key.as_bytes(), &[round as u8; 200]).unwrap();
            }
        }
        store.publish_delta().unwrap();
    }
    store.put(b"overlay", b"tail").unwrap();
    assert!(store.delta_runs().unwrap() > 0);
    let expected = {
        let mut all = Vec::new();
        let mut after: Option<Vec<u8>> = None;
        loop {
            let page = store.scan(after.as_deref(), None, 1024).unwrap();
            if page.is_empty() {
                break all;
            }
            after = Some(page.last().unwrap().0.clone());
            all.extend(page);
        }
    };
    let copy = root.path().join("compacted");
    let refused = store.compact_to(&copy).unwrap_err();
    assert_eq!(refused.kind(), io::ErrorKind::Unsupported, "{refused}");
    assert!(!copy.exists());
    store.fold_deltas_into_base().unwrap();
    assert_eq!(store.delta_runs().unwrap(), 0);
    store.compact_to(&copy).unwrap();
    let old_log = store.log.len().unwrap();
    drop(store);
    let new_log = std::fs::metadata(copy.join("records.log")).unwrap().len();
    let reopened = Store::open(&copy).unwrap();
    let mut actual = Vec::new();
    let mut after: Option<Vec<u8>> = None;
    loop {
        let page = reopened.scan(after.as_deref(), None, 1024).unwrap();
        if page.is_empty() {
            break;
        }
        after = Some(page.last().unwrap().0.clone());
        actual.extend(page);
    }
    assert_eq!(actual, expected);
    eprintln!(
        "compacted delta store: log {old_log} -> {new_log} bytes, {} live keys",
        actual.len()
    );
    assert!(new_log < old_log / 2);
}
