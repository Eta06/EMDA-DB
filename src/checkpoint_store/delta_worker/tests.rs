use super::*;
use crate::{BatchOperation, Store};
use std::path::{Path, PathBuf};

fn managed(root: &Path) -> PathBuf {
    let path = root.join("store");
    let store = Store::open(&path).unwrap();
    for n in 0..100 {
        store.put(format!("k{n:05}").as_bytes(), b"base").unwrap();
    }
    let digest = store.checkpoint_to(root.join("initial")).unwrap();
    drop(store);
    CheckpointStore::open(&path, root.join("initial"), &digest)
        .unwrap()
        .rollover_managed(root.join("managed"))
        .unwrap();
    std::fs::canonicalize(path).unwrap()
}

fn write_keys(store: &CheckpointStore, prefix: &str, count: u32) -> io::Result<()> {
    for start in (0..count).step_by(1_000) {
        let keys: Vec<_> = (start..(start + 1_000).min(count))
            .map(|n| format!("{prefix}{n:06}").into_bytes())
            .collect();
        let ops: Vec<_> = keys
            .iter()
            .map(|key| BatchOperation::Put { key, value: key })
            .collect();
        store.write_batch(&ops)?;
    }
    Ok(())
}

fn scan_all(store: &CheckpointStore) -> Vec<(Vec<u8>, Vec<u8>)> {
    let mut after: Option<Vec<u8>> = None;
    let mut all = Vec::new();
    loop {
        let page = store.scan(after.as_deref(), None, 1024).unwrap();
        if page.is_empty() {
            return all;
        }
        after = Some(page.last().unwrap().0.clone());
        all.extend(page);
    }
}

// Polls a condition the test itself makes true; it never decides ordering.
fn until(mut condition: impl FnMut() -> bool) {
    let deadline = Instant::now() + Duration::from_secs(30);
    while !condition() {
        assert!(Instant::now() < deadline, "condition not reached");
        std::thread::sleep(Duration::from_millis(1));
    }
}

fn fill_chain(store: &CheckpointStore) {
    let mut round = 0;
    while store.delta_runs().unwrap() < super::super::delta_store::MAX_CHAIN_RUNS {
        store
            .put(format!("fill{round:04}").as_bytes(), b"x")
            .unwrap();
        store.publish_delta().unwrap();
        round += 1;
    }
}

#[test]
fn the_worker_keeps_small_runs_flowing_and_reopen_matches() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = Arc::new(CheckpointStore::open_managed_with_deltas(&path).unwrap());
    let worker = CheckpointStore::start_delta_maintenance_worker(&store).unwrap();
    for round in 0..150u32 {
        write_keys(&store, &format!("r{round:03}-"), 30).unwrap();
        store
            .delete(format!("k{:05}", round % 100).as_bytes())
            .unwrap();
        store.publish_delta().unwrap();
    }
    let status = worker.stop();
    // How many folds happen depends on timing; merges always do.
    assert!(status.merges > 0, "{status:?}");
    assert_eq!(status.errors, 0, "{status:?}");
    let before = scan_all(&store);
    assert_eq!(before.len(), 150 * 30);
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(scan_all(&reopened), before);
}

#[test]
fn a_full_chain_makes_writers_wait_without_the_gate_then_proceed() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = Arc::new(CheckpointStore::open_managed_with_deltas(&path).unwrap());
    let worker = CheckpointStore::start_delta_maintenance_worker(&store).unwrap();
    worker.pause();
    fill_chain(&store);
    let snapshot_value = {
        let snapshot = store.snapshot().unwrap();
        snapshot.get(b"fill0000").unwrap()
    };
    store.put(b"waiting-key", b"v").unwrap();
    let writer = {
        let store = Arc::clone(&store);
        std::thread::spawn(move || store.publish_delta())
    };
    until(|| worker.status().waiting == 1);
    // The waiting writer holds no lock: reads and fitting writes go on.
    assert_eq!(store.get(b"fill0000").unwrap(), snapshot_value);
    store.put(b"during-wait", b"w").unwrap();
    worker.resume();
    writer.join().unwrap().unwrap();
    assert!(store.delta_runs().unwrap() < super::super::delta_store::MAX_CHAIN_RUNS);
    let status = worker.stop();
    assert!(status.waits >= 1, "{status:?}");
    assert_eq!(store.get(b"during-wait").unwrap().unwrap(), b"w");
    let before = scan_all(&store);
    drop(store);
    assert_eq!(
        scan_all(&CheckpointStore::open_managed_with_deltas(&path).unwrap()),
        before
    );
}

#[test]
fn a_wait_that_times_out_refuses_the_write_with_the_log_unchanged() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = Arc::new(CheckpointStore::open_managed_with_deltas(&path).unwrap());
    let worker = CheckpointStore::start_delta_maintenance_worker(&store).unwrap();
    worker.pause();
    fill_chain(&store);
    store.set_delta_write_wait(Duration::from_millis(50));
    // Fill the overlay so the next batch needs a new run.
    let mut n = 0u32;
    loop {
        let keys: Vec<_> = (n..n + 1_000)
            .map(|i| format!("o{i:06}").into_bytes())
            .collect();
        let ops: Vec<_> = keys
            .iter()
            .map(|key| BatchOperation::Put { key, value: key })
            .collect();
        let log_before = std::fs::metadata(path.join("records.log")).unwrap().len();
        let started = Instant::now();
        match store.write_batch(&ops) {
            Ok(()) => n += 1_000,
            Err(error) => {
                assert_eq!(error.kind(), io::ErrorKind::StorageFull, "{error}");
                assert!(started.elapsed() >= Duration::from_millis(50));
                let log_after = std::fs::metadata(path.join("records.log")).unwrap().len();
                assert_eq!(log_before, log_after, "nothing appended");
                break;
            }
        }
    }
    assert!(store.get(format!("o{n:06}").as_bytes()).unwrap().is_none());
    let status = worker.stop();
    assert!(status.rejections >= 1, "{status:?}");
    // The store still serves every acknowledged write.
    assert_eq!(
        store
            .get(format!("o{:06}", n - 1).as_bytes())
            .unwrap()
            .unwrap(),
        format!("o{:06}", n - 1).into_bytes()
    );
}

#[test]
fn stopping_the_worker_wakes_waiting_writers() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = Arc::new(CheckpointStore::open_managed_with_deltas(&path).unwrap());
    let worker = CheckpointStore::start_delta_maintenance_worker(&store).unwrap();
    worker.pause();
    fill_chain(&store);
    store.put(b"x", b"y").unwrap();
    let writer = {
        let store = Arc::clone(&store);
        std::thread::spawn(move || {
            let started = Instant::now();
            (store.publish_delta(), started.elapsed())
        })
    };
    until(|| worker.status().waiting == 1);
    let status = worker.stop();
    let (result, waited) = writer.join().unwrap();
    assert_eq!(result.unwrap_err().kind(), io::ErrorKind::StorageFull);
    assert!(waited < Duration::from_secs(10), "{waited:?}");
    assert!(status.stopped);
    // Without a worker a full chain refuses at once.
    let started = Instant::now();
    assert!(store.publish_delta().is_err());
    assert!(started.elapsed() < Duration::from_secs(1));
}

#[test]
fn snapshots_keep_their_view_while_the_worker_merges_and_folds() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = Arc::new(CheckpointStore::open_managed_with_deltas(&path).unwrap());
    for round in 0..9u32 {
        write_keys(&store, &format!("s{round}-"), 10).unwrap();
        store.publish_delta().unwrap();
    }
    store.delete(b"k00001").unwrap();
    let snapshot = store.snapshot().unwrap();
    let worker = CheckpointStore::start_delta_maintenance_worker(&store).unwrap();
    until(|| {
        let status = worker.status();
        status.merges + status.folds > 0 && status.waiting == 0
    });
    store.put(b"k00001", b"after").unwrap();
    assert!(snapshot.get(b"k00001").unwrap().is_none());
    assert_eq!(snapshot.get(b"s8-000009").unwrap().unwrap(), b"s8-000009");
    assert_eq!(store.get(b"k00001").unwrap().unwrap(), b"after");
    drop(snapshot);
    worker.stop();
}

// Distinct keys up to 500 short of the 16,384-key overlay, so a 1,000-key
// batch needs a new run.
fn fill_overlay(store: &CheckpointStore) -> u32 {
    let target = 16_384 - 500;
    let mut n = 0u32;
    while (n as usize) < target {
        let end = (n + 500).min(target as u32);
        let keys: Vec<_> = (n..end).map(|i| format!("ov{i:06}").into_bytes()).collect();
        let ops: Vec<_> = keys
            .iter()
            .map(|key| BatchOperation::Put { key, value: key })
            .collect();
        store.write_batch(&ops).unwrap();
        n = end;
    }
    n
}

fn overflow_batch(start: u32) -> Vec<Vec<u8>> {
    (start..start + 1_000)
        .map(|i| format!("ov{i:06}").into_bytes())
        .collect()
}

#[test]
fn detailed_writes_wait_for_room_and_report_a_timeout_as_rejected() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = Arc::new(CheckpointStore::open_managed_with_deltas(&path).unwrap());
    let worker = CheckpointStore::start_delta_maintenance_worker(&store).unwrap();
    worker.pause();
    fill_chain(&store);
    let filled = fill_overlay(&store);
    // Times out: rejected before submission, log unchanged.
    store.set_delta_write_wait(Duration::from_millis(50));
    let keys = overflow_batch(filled);
    let ops: Vec<_> = keys
        .iter()
        .map(|key| BatchOperation::Put { key, value: key })
        .collect();
    let log_before = std::fs::metadata(path.join("records.log")).unwrap().len();
    match store.write_batch_detailed(&ops) {
        Err(crate::MutationFailure::Rejected(error)) => {
            assert_eq!(error.kind(), io::ErrorKind::StorageFull, "{error}");
        }
        other => panic!("{other:?}"),
    }
    assert_eq!(
        std::fs::metadata(path.join("records.log")).unwrap().len(),
        log_before
    );
    // With time to wait it proceeds once maintenance makes room.
    store.set_delta_write_wait(Duration::from_secs(30));
    let writer = {
        let store = Arc::clone(&store);
        std::thread::spawn(move || {
            let keys = overflow_batch(filled);
            let ops: Vec<_> = keys
                .iter()
                .map(|key| BatchOperation::Put { key, value: key })
                .collect();
            store.write_batch_detailed(&ops)
        })
    };
    until(|| worker.status().waiting == 1);
    worker.resume();
    writer.join().unwrap().unwrap();
    worker.stop();
    assert!(
        store
            .get(format!("ov{:06}", filled + 999).as_bytes())
            .unwrap()
            .is_some()
    );
}

#[test]
fn transactions_wait_before_the_callback_and_never_run_it_twice() {
    use std::sync::atomic::{AtomicUsize, Ordering};
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = Arc::new(CheckpointStore::open_managed_with_deltas(&path).unwrap());
    let worker = CheckpointStore::start_delta_maintenance_worker(&store).unwrap();
    worker.pause();
    fill_chain(&store);
    let filled = fill_overlay(&store);
    // Crowded: the transaction waits before its callback runs.
    let calls = Arc::new(AtomicUsize::new(0));
    let writer = {
        let store = Arc::clone(&store);
        let calls = Arc::clone(&calls);
        std::thread::spawn(move || {
            store.transaction(|tx| {
                calls.fetch_add(1, Ordering::SeqCst);
                for key in overflow_batch(filled) {
                    tx.put(&key, &key)?;
                }
                Ok(())
            })
        })
    };
    until(|| worker.status().waiting == 1);
    assert_eq!(calls.load(Ordering::SeqCst), 0, "no callback while waiting");
    worker.resume();
    writer.join().unwrap().unwrap();
    assert_eq!(calls.load(Ordering::SeqCst), 1);
    worker.pause();
    // Not crowded yet, so the callback runs; its commit then needs a new run
    // the full chain cannot take. The refusal is returned, not retried.
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = Arc::new(CheckpointStore::open_managed_with_deltas(&path).unwrap());
    let fresh = CheckpointStore::start_delta_maintenance_worker(&store).unwrap();
    fresh.pause();
    fill_chain(&store);
    // Not crowded when the callback starts; unrelated writes fill the
    // overlay while it runs, so its commit needs a run the chain cannot
    // take. The refusal is returned, not retried.
    let log_before = store.log.len().unwrap();
    let calls = AtomicUsize::new(0);
    let result = store.transaction_detailed(
        super::super::CheckpointTransactionMode::ReadSet,
        None,
        None,
        |tx| {
            calls.fetch_add(1, Ordering::SeqCst);
            fill_overlay(&store);
            for i in 0..1_000u32 {
                let key = format!("tx{i:06}").into_bytes();
                tx.put(&key, &key)?;
            }
            Ok(())
        },
    );
    let log_filled = store.log.len().unwrap();
    match result {
        Err(crate::TransactionFailure::Rejected(error)) => {
            assert_eq!(error.kind(), io::ErrorKind::StorageFull, "{error}");
        }
        other => panic!("{other:?}"),
    }
    assert_eq!(calls.load(Ordering::SeqCst), 1, "the callback ran once");
    // The unrelated writes appended; the refused commit appended nothing.
    assert!(log_filled > log_before);
    assert_eq!(store.log.len().unwrap(), log_filled);
    assert!(store.get(b"tx000000").unwrap().is_none());
    fresh.stop();
    worker.stop();
}
