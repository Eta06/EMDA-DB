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
fn timed_batch_rejects_a_busy_gate_and_over_quota_without_partial_writes() {
    use std::time::{Duration, Instant};
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let batch = [
        BatchOperation::Put {
            key: b"k00001",
            value: b"changed",
        },
        BatchOperation::Put {
            key: b"second",
            value: &[42; 8192],
        },
    ];
    let before = store.log.len().unwrap();
    std::thread::scope(|scope| {
        let gate = store.write().unwrap();
        let (tx, rx) = std::sync::mpsc::channel();
        let db = &store;
        scope.spawn(move || {
            let result =
                db.write_batch_detailed_until(&batch, Instant::now() + Duration::from_millis(25));
            tx.send(result).unwrap();
        });
        let result = rx.recv_timeout(Duration::from_secs(5)).unwrap();
        drop(gate);
        assert!(
            matches!(result, Err(crate::MutationFailure::Rejected(e)) if e.kind() == io::ErrorKind::TimedOut)
        );
    });
    store.set_delta_quota(Some(used(&store) + 4096)).unwrap();
    let until = || Instant::now() + Duration::from_secs(5);
    assert!(matches!(store.write_batch_detailed_until(&batch, until()),
        Err(crate::MutationFailure::Rejected(e)) if is_quota(&e)));
    assert_eq!(store.log.len().unwrap(), before);
    assert_eq!(store.get(b"k00001").unwrap().as_deref(), Some(&b"base"[..]));
    assert_eq!(store.get(b"second").unwrap(), None);
    store.set_delta_quota(None).unwrap();
    store.write_batch_detailed_until(&batch, until()).unwrap();
    drop(store);
    let db = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(db.get(b"k00001").unwrap().unwrap(), b"changed");
    assert_eq!(db.get(b"second").unwrap().unwrap(), [42; 8192]);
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

// ---- Reclaim reserve -------------------------------------------------

fn status(store: &CheckpointStore) -> DeltaQuotaStatus {
    store.delta_quota_status().unwrap()
}

// The invariant at a quiescent point: every store file, the log and the
// reserve fit the limit.
fn assert_invariant(store: &CheckpointStore) {
    let quota = status(store);
    let on_disk = used(store);
    assert!(
        on_disk + quota.reclaim_reserve_bytes <= quota.limit.unwrap(),
        "used {on_disk} + reserve {} > limit {:?}",
        quota.reclaim_reserve_bytes,
        quota.limit
    );
}

#[test]
fn the_reserve_refuses_writes_before_the_quota_is_full_and_reclaim_restores_them() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let limit = used(&store) + 400_000;
    store.set_delta_quota(Some(limit)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    // Churn the same keys, publishing runs, until the reserve refuses.
    let mut model = std::collections::HashMap::new();
    let mut round = 0u32;
    let refusal = 'churn: loop {
        for i in 0..300u32 {
            let key = format!("r{i:04}");
            let value = format!("{round}-{i}").repeat(10);
            match store.put(key.as_bytes(), value.as_bytes()) {
                Ok(()) => {
                    model.insert(key, value);
                }
                Err(error) => break 'churn error,
            }
        }
        let _ = store.publish_delta();
        round += 1;
    };
    assert!(is_quota(&refusal), "{refusal}");
    assert!(refusal.to_string().contains("reclaim reserve"), "{refusal}");
    let quota = status(&store);
    let on_disk = used(&store);
    assert!(
        on_disk < limit,
        "refused before the quota was full: {on_disk} < {limit}"
    );
    assert_invariant(&store);
    let usable = on_disk as f64 / limit as f64;
    eprintln!(
        "reserve refusal at {on_disk} of {limit} bytes ({:.1}% usable), reserve {}, live bound {} keys / {} bytes",
        usable * 100.0,
        quota.reclaim_reserve_bytes,
        quota.live_keys_bound,
        quota.live_record_bytes_bound
    );
    // A reclaim with no grant fits because the reserve kept its room.
    let previous = path.with_file_name("store.reclaim");
    let (store, report) = store
        .reclaim_delta(&previous, 0)
        .map_err(|(_, e)| e)
        .unwrap();
    assert!(report.new_bytes < on_disk);
    store.set_delta_quota(Some(limit)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    assert_invariant(&store);
    // Writable again, and exact after reopen.
    for i in 0..300u32 {
        let key = format!("r{i:04}");
        let value = format!("after-{i}");
        store.put(key.as_bytes(), value.as_bytes()).unwrap();
        model.insert(key, value);
    }
    assert_invariant(&store);
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    for (key, value) in &model {
        assert_eq!(
            reopened.get(key.as_bytes()).unwrap().unwrap(),
            value.as_bytes()
        );
    }
}

#[test]
fn the_reserve_admits_the_exact_bound_and_refuses_one_byte_more() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    store.set_delta_quota(Some(u64::MAX / 4)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    let (key, value) = (b"edge-key".as_slice(), [9_u8; 100]);
    let record =
        (crate::record::HEADER_SIZE + key.len() + value.len() + crate::record::CHECKSUM_SIZE)
            as u64;
    // What one more new key's put needs: its record in the log, and in the
    // reserve its compacted record plus its checkpoint entry.
    let need = |store: &CheckpointStore| {
        let quota = status(store);
        quota.log_bytes
            + quota.file_bytes
            + quota.reserved_bytes
            + quota.reclaim_reserve_bytes
            + record
            + record
            + crate::checkpoint::ENTRY_FIXED_BYTES
            + key.len() as u64
    };
    let exact = need(&store);
    store.set_delta_quota(Some(exact - 1)).unwrap();
    let refused = store.put(key, &value).unwrap_err();
    assert!(is_quota(&refused), "{refused}");
    store.set_delta_quota(Some(exact)).unwrap();
    store.put(key, &value).unwrap();
    assert_invariant(&store);
    // The same key again while its put is in the overlay: the old put is
    // released, so only the log grows; the reserve stays the same.
    let quota = status(&store);
    let exact = quota.log_bytes
        + quota.file_bytes
        + quota.reserved_bytes
        + quota.reclaim_reserve_bytes
        + record;
    store.set_delta_quota(Some(exact - 1)).unwrap();
    assert!(is_quota(&store.put(key, &value).unwrap_err()));
    store.set_delta_quota(Some(exact)).unwrap();
    store.put(key, &value).unwrap();
    assert_eq!(
        status(&store).reclaim_reserve_bytes,
        quota.reclaim_reserve_bytes
    );
    // A delete of it releases the put from the reserve.
    store.set_delta_quota(Some(u64::MAX / 4)).unwrap();
    store.delete(key).unwrap();
    assert!(status(&store).reclaim_reserve_bytes < quota.reclaim_reserve_bytes);
}

#[test]
fn concurrent_appends_and_maintenance_keep_the_reserve_and_a_reclaim_fits() {
    use crate::checkpoint_store::delta_store::{Hooks, MaintenanceBarriers, MaintenanceOutcome};

    fn append_until_quota(store: &CheckpointStore, writer: usize) -> (usize, Model) {
        let mut acked = Model::new();
        // Cycle through a small live set so the reserve must release old
        // versions. Even one writer cannot fit 1,024 such records in 1 MiB.
        for n in 0..1024 {
            let key = format!("t{writer}-{:02}", n % 16).into_bytes();
            let mut value = format!("{writer}:{n}").into_bytes();
            value.resize(1024, 0);
            if let Err(error) = store.put(&key, &value) {
                assert!(is_quota(&error), "{error}");
                return (n, acked);
            }
            acked.insert(key, value);
        }
        panic!("writer {writer} never reached the quota");
    }

    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let limit = used(&store) + 1024 * 1024;
    store.set_delta_quota(Some(limit)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();

    // Capture three eligible runs while there is still room to stage the
    // merge. Writers on a fast filesystem can otherwise fill the quota
    // before a timer-driven publisher has created the third run.
    let mut model = model_of_managed();
    for n in 0..3 {
        let key = format!("seed-{n}").into_bytes();
        store.put(&key, b"initial").unwrap();
        store.publish_delta().unwrap();
        model.insert(key, b"initial".to_vec());
    }
    let seeded = model.len();
    let outcome = store
        .run_delta_maintenance_with(
            MaintenanceBarriers {
                after_capture: &mut || {
                    // A newer run must survive the merge of the captured prefix.
                    store.put(b"seed-0", b"newer")?;
                    store.publish_delta()?;
                    Ok(())
                },
                before_publish: &mut || {
                    // The verified output and its reservation are both live.
                    // Saturate the quota with eight disjoint writer streams.
                    assert!(status(&store).reserved_bytes > 0);
                    let shared = &store;
                    std::thread::scope(|scope| {
                        let writers: Vec<_> = (0..8)
                            .map(|t| scope.spawn(move || append_until_quota(shared, t)))
                            .collect();
                        let mut writes = 0;
                        for writer in writers {
                            let (count, acked) = writer.join().unwrap();
                            model.extend(acked);
                            writes += count;
                        }
                        assert!(writes > model.len() - seeded, "expected overwrites");
                    });
                    assert_invariant(&store);
                    Ok(())
                },
            },
            Hooks {
                before_manifest: || Ok(()),
                sync_manifest: crate::checkpoint_store::selection::sync_ancestors,
                before_cleanup: || Ok(()),
            },
        )
        .unwrap();
    assert!(
        matches!(outcome, MaintenanceOutcome::Merged { inputs: 3, .. }),
        "{outcome:?}"
    );
    assert_eq!(store.delta_runs().unwrap(), 2);
    assert_eq!(status(&store).reserved_bytes, 0);
    assert_invariant(&store);
    model.insert(b"seed-0".to_vec(), b"newer".to_vec());
    assert!(model.len() > seeded);
    assert_eq!(contents(&store), model);
    let previous = path.with_file_name("store.reclaim");
    let (store, _) = store
        .reclaim_delta(&previous, 0)
        .map_err(|(_, e)| e)
        .unwrap();
    assert_eq!(contents(&store), model);
    for (key, value) in &model {
        assert_eq!(store.get(key).unwrap().as_deref(), Some(&value[..]));
    }
}

// SIGKILL while writes are being refused by the reserve: reopening rebuilds
// the bound from the base, runs and overlay, the invariant still holds and
// a reclaim with no grant fits.
#[test]
fn sigkill_then_reopen_rebuilds_the_reserve() {
    use std::io::{BufRead, Write};
    const CHILD: &str = "EMDA_RESERVE_SIGKILL_CHILD";
    if let Ok(spec) = std::env::var(CHILD) {
        let (path, limit) = spec.split_once('|').unwrap();
        let store = Arc::new(CheckpointStore::open_managed_with_deltas(path).unwrap());
        store.set_delta_quota(Some(limit.parse().unwrap())).unwrap();
        store.set_delta_reclaim_reserve(true).unwrap();
        let _worker = CheckpointStore::start_delta_maintenance_worker(&store).unwrap();
        let mut out = std::io::stdout();
        for n in 0..u32::MAX {
            let key = format!("s{:05}", n % 2_000);
            let value = format!("{n}").repeat(6);
            match store.put(key.as_bytes(), value.as_bytes()) {
                Ok(()) => writeln!(out, "ack {key} {value}").unwrap(),
                Err(_) => writeln!(out, "refused").unwrap(),
            }
            out.flush().unwrap();
        }
        unreachable!();
    }
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let limit = {
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        used(&store) + 600_000
    };
    let mut child = std::process::Command::new(std::env::current_exe().unwrap())
        .args([
            "--exact",
            "checkpoint_store::delta_quota::tests::sigkill_then_reopen_rebuilds_the_reserve",
            "--nocapture",
            "--test-threads=1",
        ])
        .env(CHILD, format!("{}|{limit}", path.display()))
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::null())
        .spawn()
        .unwrap();
    let mut model = std::collections::HashMap::new();
    let mut refusals = 0;
    let mut lines = std::io::BufReader::new(child.stdout.take().unwrap()).lines();
    while refusals < 20 {
        let Some(Ok(line)) = lines.next() else { break };
        let mut parts = line.split(' ');
        match parts.next() {
            Some("ack") => {
                let (key, value) = (parts.next().unwrap(), parts.next().unwrap());
                model.insert(key.to_owned(), value.to_owned());
            }
            Some("refused") => refusals += 1,
            _ => {}
        }
    }
    child.kill().unwrap();
    child.wait().unwrap();
    for line in lines.map_while(Result::ok) {
        let mut parts = line.split(' ');
        if parts.next() == Some("ack") {
            let (key, value) = (parts.next().unwrap(), parts.next().unwrap());
            model.insert(key.to_owned(), value.to_owned());
        }
    }
    assert!(refusals >= 20, "the reserve refused writes before the kill");
    let store =
        crate::test_support::retry_lock(|| CheckpointStore::open_managed_with_deltas(&path))
            .unwrap();
    store.set_delta_quota(Some(limit)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    assert_invariant(&store);
    assert!(status(&store).reclaim_reserve_bytes > 0);
    for (key, value) in &model {
        assert_eq!(
            store.get(key.as_bytes()).unwrap().unwrap(),
            value.as_bytes()
        );
    }
    let previous = path.with_file_name("store.reclaim");
    let (store, _) = store
        .reclaim_delta(&previous, 0)
        .map_err(|(_, e)| e)
        .unwrap();
    for (key, value) in &model {
        assert_eq!(
            store.get(key.as_bytes()).unwrap().unwrap(),
            value.as_bytes()
        );
    }
    eprintln!(
        "reserve after SIGKILL: {} acknowledged keys exact, reclaim fit",
        model.len()
    );
}

// A run refused by the quota is refused before the log prefix is hashed:
// the cached prefix hash survives, so repeated refusals stay cheap.
#[test]
fn a_refused_run_keeps_the_cached_prefix_hash() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    for i in 0..200u32 {
        store.put(format!("p{i:04}").as_bytes(), b"v").unwrap();
    }
    store.publish_delta().unwrap();
    for i in 0..200u32 {
        store.put(format!("q{i:04}").as_bytes(), b"v").unwrap();
    }
    assert!(store.read().unwrap().prefix_hash.is_some());
    store.set_delta_quota(Some(used(&store) + 100)).unwrap();
    for _ in 0..3 {
        assert!(is_quota(&store.publish_delta().unwrap_err()));
        assert!(store.read().unwrap().prefix_hash.is_some(), "hash kept");
    }
    store.set_delta_quota(None).unwrap();
    store.publish_delta().unwrap();
}

// ---- Reserve candidates: the bound never falls below the live data ----

// Exact live data by a full scan (test oracle only).
fn exact_live(store: &CheckpointStore) -> LiveSize {
    let mut live = LiveSize::default();
    let mut after: Option<Vec<u8>> = None;
    loop {
        let page = store.scan(after.as_deref(), None, 1024).unwrap();
        let Some(last) = page.last() else { break };
        for (key, value) in &page {
            live = live.add(LiveSize::put(key.len(), value.len()));
        }
        after = Some(last.0.clone());
    }
    live
}

fn assert_bound_covers(store: &CheckpointStore, context: &str) {
    let quota = status(store);
    let exact = exact_live(store);
    assert!(
        quota.live_keys_bound >= exact.keys
            && quota.live_key_bytes_bound >= exact.key_bytes
            && quota.live_record_bytes_bound >= exact.record_bytes,
        "{context}: bound {}/{}/{} below exact {exact:?}",
        quota.live_keys_bound,
        quota.live_key_bytes_bound,
        quota.live_record_bytes_bound
    );
}

// A deterministic mix of puts, overwrites, deletes (also of absent keys),
// runs and folds, checked after every step for each candidate.
#[test]
fn every_candidate_bound_covers_live_data_through_writes_runs_and_folds() {
    for (fold_bound, lookup, inline) in [
        (false, false, false),
        (true, false, false),
        (false, true, false),
        (true, true, false),
        (true, true, true),
    ] {
        let root = tempfile::tempdir().unwrap();
        let path = managed(root.path());
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        store.set_delta_quota(Some(u64::MAX / 4)).unwrap();
        store.set_delta_reclaim_reserve(true).unwrap();
        store
            .set_delta_reclaim_reserve_options(fold_bound, lookup)
            .unwrap();
        store.set_delta_inline_values(inline).unwrap();
        let mut seed = 0x9e37_79b9_u64;
        let mut next = || {
            seed ^= seed << 13;
            seed ^= seed >> 7;
            seed ^= seed << 17;
            seed
        };
        for step in 0..600u32 {
            let key = format!("m{:03}", next() % 400).into_bytes();
            match next() % 10 {
                0..=5 => {
                    let value = vec![b'v'; (next() % 300) as usize];
                    store.put(&key, &value).unwrap();
                }
                6..=7 => store.delete(&key).unwrap(),
                8 => {
                    let ops: Vec<_> = (0..4)
                        .map(|n| format!("b{:03}", (next() + n) % 400).into_bytes())
                        .collect();
                    let batch: Vec<_> = ops
                        .iter()
                        .map(|key| crate::BatchOperation::Put {
                            key,
                            value: b"batch",
                        })
                        .collect();
                    store.write_batch(&batch).unwrap();
                }
                _ => {
                    let _ = store.publish_delta();
                }
            }
            if step % 200 == 150 && store.delta_runs().unwrap() > 0 {
                // A fold's output never exceeds the bound it was given.
                let quota = store.delta_quota_status().unwrap();
                let bound_before = store.fold_part_of(&store.read().unwrap()).unwrap();
                store.fold_deltas_into_base().unwrap();
                let state = store.read().unwrap();
                assert!(
                    state.view.base.file_bytes() <= bound_before,
                    "fold output {} above its bound {bound_before} ({quota:?})",
                    state.view.base.file_bytes()
                );
            }
            if step % 50 == 0 {
                assert_bound_covers(
                    &store,
                    &format!("{fold_bound}/{lookup}/{inline} step {step}"),
                );
            }
        }
        assert_bound_covers(&store, &format!("{fold_bound}/{lookup}/{inline} end"));
        let quota = status(&store);
        eprintln!(
            "candidate fold_bound={fold_bound} lookup={lookup} inline={inline}: bound {} keys / {} record bytes, exact {:?}, reserve {}",
            quota.live_keys_bound,
            quota.live_record_bytes_bound,
            exact_live(&store),
            quota.reclaim_reserve_bytes
        );
        drop(store);
        // Reopen rebuilds the bound; it still covers the data.
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        store.set_delta_reclaim_reserve(true).unwrap();
        assert_bound_covers(&store, "after reopen");
    }
}

// Group commit with the lookup candidate: one key written in queue order
// inside groups, with tombstones, by many writers; the bound still covers
// the live data and a reclaim with no grant fits a reserve-limited quota.
#[test]
fn grouped_writes_of_one_key_with_tombstones_keep_the_bound() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    store.set_delta_group_commit(true).unwrap();
    store.set_delta_quota(Some(u64::MAX / 4)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    store.set_delta_reclaim_reserve_options(true, true).unwrap();
    let deadline = || std::time::Instant::now() + std::time::Duration::from_secs(30);
    std::thread::scope(|scope| {
        for t in 0..12u32 {
            let store = &store;
            scope.spawn(move || {
                for n in 0..300u32 {
                    let key = format!("hot{}", n % 5).into_bytes();
                    let outcome = if (n + t) % 4 == 0 {
                        store.write_point_detailed_until(
                            crate::BatchOperation::Delete { key: &key },
                            deadline(),
                        )
                    } else {
                        let value = vec![t as u8; 10 + (n % 50) as usize];
                        store.write_point_detailed_until(
                            crate::BatchOperation::Put {
                                key: &key,
                                value: &value,
                            },
                            deadline(),
                        )
                    };
                    outcome.unwrap();
                }
            });
        }
    });
    assert!(store.delta_group_commit_status().largest_group > 1);
    assert_bound_covers(&store, "grouped hot keys");
    let quota = status(&store);
    // Five hot keys: the bound stays near them, not near 3,600 writes.
    assert!(quota.live_keys_bound <= 5 + 100 + 1, "{quota:?}");
    let limit = used(&store) + quota.reclaim_reserve_bytes;
    store.set_delta_quota(Some(limit)).unwrap();
    let previous = path.with_file_name("store.reclaim");
    store
        .reclaim_delta(&previous, 0)
        .map_err(|(_, e)| e)
        .unwrap();
}

// With lookup releases, overlay tombstones hide base keys that a fold of
// the base and runs still writes: the fold bound must count them.
#[test]
fn overlay_tombstones_of_base_keys_stay_within_the_fold_bound() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    for i in 0..600u32 {
        store.put(format!("t{i:04}").as_bytes(), &[1; 50]).unwrap();
    }
    store.publish_delta().unwrap();
    store.fold_deltas_into_base().unwrap();
    // A run to fold, then deletes of base keys left in the overlay.
    for i in 0..10u32 {
        store.put(format!("n{i:04}").as_bytes(), &[2; 50]).unwrap();
    }
    store.publish_delta().unwrap();
    store.set_delta_quota(Some(u64::MAX / 4)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    store.set_delta_reclaim_reserve_options(true, true).unwrap();
    for i in 0..500u32 {
        store.delete(format!("t{i:04}").as_bytes()).unwrap();
    }
    let bound = store.fold_part_of(&store.read().unwrap()).unwrap();
    store.fold_deltas_into_base().unwrap();
    let written = store.read().unwrap().view.base.file_bytes();
    assert!(
        written <= bound,
        "fold wrote {written} above its bound {bound}"
    );
    assert_bound_covers(&store, "after fold");
}

// ---- Batch releases under `reserve_lookup` ---------------------------

fn reserved_store(path: &Path, lookup: bool) -> CheckpointStore {
    let store = CheckpointStore::open_managed_with_deltas(path).unwrap();
    store.set_delta_quota(Some(u64::MAX / 4)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    store
        .set_delta_reclaim_reserve_options(true, lookup)
        .unwrap();
    store
}

// The same 8 KiB value rewritten to one key under a 1 MiB quota, as a plain
// put and as a one-write batch (how a document update commits).
#[test]
fn one_write_batches_are_admitted_like_puts_under_a_tight_quota() {
    let count = |lookup: bool, batch: bool| {
        let root = tempfile::tempdir().unwrap();
        let path = managed(root.path());
        let store = reserved_store(&path, lookup);
        store.set_delta_quota(Some(1024 * 1024)).unwrap();
        let value = vec![7_u8; 8 * 1024];
        let mut writes = 0_u32;
        let error = loop {
            let written = if batch {
                store.write_batch(&[BatchOperation::Put {
                    key: b"doc",
                    value: &value,
                }])
            } else {
                store.put(b"doc", &value)
            };
            match written {
                Ok(()) => writes += 1,
                Err(error) => break error,
            }
        };
        assert!(is_quota(&error), "{error}");
        assert_invariant(&store);
        writes
    };
    let (puts, batches) = (count(true, false), count(true, true));
    let (plain_puts, plain_batches) = (count(false, false), count(false, true));
    eprintln!(
        "1 MiB quota, 8 KiB rewrites: lookup puts {puts} batches {batches}; \
         no lookup puts {plain_puts} batches {plain_batches}"
    );
    // A batch record only adds its own framing to each write.
    assert!(batches >= puts - 2, "batches {batches} puts {puts}");
    // Without lookup the conservative bound stays.
    assert!(plain_batches < batches * 2 / 3, "{plain_batches}");
}

type Model = std::collections::BTreeMap<Vec<u8>, Vec<u8>>;

fn contents(store: &CheckpointStore) -> Model {
    let mut all = Model::new();
    let mut after: Option<Vec<u8>> = None;
    loop {
        let page = store.scan(after.as_deref(), None, 1024).unwrap();
        let Some(last) = page.last() else { break all };
        after = Some(last.0.clone());
        all.extend(page);
    }
}

fn model_of_managed() -> Model {
    (0..100)
        .map(|n| (format!("k{n:05}").into_bytes(), b"base".to_vec()))
        .collect()
}

// A batch over few keys, so that it repeats them: puts of small and large
// values and deletes, of base keys, new keys and keys that do not exist.
fn random_batch(next: &mut impl FnMut() -> u64) -> Vec<(Vec<u8>, Option<Vec<u8>>)> {
    (0..1 + next() % 8)
        .map(|_| {
            let key = if next() % 2 == 0 {
                format!("k{:05}", next() % 12)
            } else {
                format!("n{:05}", next() % 12)
            };
            let value = (next() % 3 != 0).then(|| vec![next() as u8; (next() % 200) as usize]);
            (key.into_bytes(), value)
        })
        .collect()
}

fn write(
    store: &CheckpointStore,
    model: &mut Model,
    batch: &[(Vec<u8>, Option<Vec<u8>>)],
) -> io::Result<()> {
    let operations: Vec<_> = batch
        .iter()
        .map(|(key, value)| match value {
            Some(value) => BatchOperation::Put { key, value },
            None => BatchOperation::Delete { key },
        })
        .collect();
    store.write_batch(&operations)?;
    for (key, value) in batch {
        match value {
            Some(value) => model.insert(key.clone(), value.clone()),
            None => model.remove(key),
        };
    }
    Ok(())
}

fn generator(mut seed: u64) -> impl FnMut() -> u64 {
    move || {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        seed
    }
}

fn assert_bound_is_exact(store: &CheckpointStore, model: &Model, context: &str) {
    let exact = model
        .iter()
        .fold(LiveSize::default(), |live, (key, value)| {
            live.add(LiveSize::put(key.len(), value.len()))
        });
    let quota = status(store);
    assert_eq!(
        (
            quota.live_keys_bound,
            quota.live_key_bytes_bound,
            quota.live_record_bytes_bound
        ),
        (exact.keys, exact.key_bytes, exact.record_bytes),
        "{context}"
    );
}

// Until a fold, every release is the current version, so the bound equals the
// live data after every batch, also across runs and under an old snapshot.
// After folds it may only overcount.
#[test]
fn batch_releases_keep_the_bound_exact_until_a_fold_and_covering_after() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = reserved_store(&path, true);
    let mut model = model_of_managed();
    let mut next = generator(0x2545_f491_4f6c_dd1d);
    let mut pinned = None;
    for step in 0..600_u32 {
        if step % 90 == 40 {
            pinned = Some((store.snapshot().unwrap(), model.clone()));
        }
        write(&store, &mut model, &random_batch(&mut next)).unwrap();
        // Few enough runs to stay within one chain until the first fold.
        if next() % 16 == 0 && store.delta_runs().unwrap() < 6 {
            store.publish_delta().unwrap();
        }
        if step < 300 {
            assert_bound_is_exact(&store, &model, &format!("step {step}"));
        } else if step % 25 == 0 && store.delta_runs().unwrap() > 0 {
            let bound = store.fold_part_of(&store.read().unwrap()).unwrap();
            store.fold_deltas_into_base().unwrap();
            assert!(store.read().unwrap().view.base.file_bytes() <= bound);
        }
        assert_bound_covers(&store, &format!("step {step}"));
        if let Some((snapshot, then)) = &pinned {
            for (key, value) in then.iter().take(3) {
                assert_eq!(snapshot.get(key).unwrap().as_ref(), Some(value));
            }
        }
    }
    drop(pinned);
    assert_eq!(contents(&store), model);
    drop(store);
    let store = reserved_store(&path, true);
    assert_eq!(contents(&store), model);
    assert_bound_covers(&store, "after reopen");
}

#[test]
fn tight_quota_batches_refuse_without_effect_and_reclaim_without_a_grant() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = reserved_store(&path, true);
    let limit = used(&store) + 300_000;
    store.set_delta_quota(Some(limit)).unwrap();
    let mut model = model_of_managed();
    let mut next = generator(0x9e37_79b9_7f4a_7c15);
    let mut written = 0_u32;
    let (refused, error) = loop {
        let batch = random_batch(&mut next);
        let before = (status(&store), used(&store));
        match write(&store, &mut model, &batch) {
            Ok(()) => written += 1,
            Err(error) => {
                assert_eq!((status(&store), used(&store)), before);
                break (batch, error);
            }
        }
        assert_invariant(&store);
        if written % 16 == 0 {
            let _ = store.publish_delta();
        }
    };
    assert!(is_quota(&error), "{error}");
    assert!(written > 100, "{written}");
    assert!(write(&store, &mut model, &refused).is_err());
    assert_eq!(contents(&store), model);
    let previous = path.with_file_name("store.reclaim");
    let (store, _) = store
        .reclaim_delta(&previous, 0)
        .map_err(|(_, e)| e)
        .unwrap();
    assert_eq!(contents(&store), model);
    store.set_delta_quota(Some(limit)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    store.set_delta_reclaim_reserve_options(true, true).unwrap();
    write(&store, &mut model, &refused).unwrap();
    assert_invariant(&store);
    drop(store);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(contents(&store), model);
}

// Batches that replace and delete captured keys while a fold builds its base:
// the bound installed by the fold still covers the data.
#[test]
fn batches_during_a_fold_keep_the_bound_covering() {
    use crate::checkpoint_store::delta_store::{Hooks, MaintenanceBarriers, MaintenanceOutcome};
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = reserved_store(&path, true);
    let mut model = model_of_managed();
    let mut next = generator(0xd1b5_4a32_d192_ed03);
    for _ in 0..40 {
        write(&store, &mut model, &random_batch(&mut next)).unwrap();
    }
    store.publish_delta().unwrap();
    for _ in 0..10 {
        write(&store, &mut model, &random_batch(&mut next)).unwrap();
    }
    let mut during = |model: &mut Model| {
        for _ in 0..30 {
            write(&store, model, &random_batch(&mut next)).unwrap();
        }
        assert_bound_covers(&store, "during fold");
    };
    let shared = std::cell::RefCell::new((&mut during, &mut model));
    let run = || {
        let (during, model) = &mut *shared.borrow_mut();
        during(model);
        Ok(())
    };
    let (mut after_capture, mut before_publish) = (run, run);
    let outcome = store
        .fold_into_base_with(
            MaintenanceBarriers {
                after_capture: &mut after_capture,
                before_publish: &mut before_publish,
            },
            Hooks {
                before_manifest: || Ok(()),
                sync_manifest: crate::checkpoint_store::selection::sync_ancestors,
                before_cleanup: || Ok(()),
            },
        )
        .unwrap();
    assert!(
        matches!(outcome, MaintenanceOutcome::Folded { .. }),
        "{outcome:?}"
    );
    assert_bound_covers(&store, "after fold");
    for _ in 0..100 {
        write(&store, &mut model, &random_batch(&mut next)).unwrap();
        assert_bound_covers(&store, "after fold batches");
    }
    let limit = used(&store) + status(&store).reclaim_reserve_bytes;
    store.set_delta_quota(Some(limit)).unwrap();
    let previous = path.with_file_name("store.reclaim");
    let (store, _) = store
        .reclaim_delta(&previous, 0)
        .map_err(|(_, e)| e)
        .unwrap();
    assert_eq!(contents(&store), model);
}

#[test]
fn a_conflicting_transaction_releases_nothing() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = reserved_store(&path, true);
    let mut after_outside_write = None;
    store
        .transaction(|transaction| {
            transaction.get(b"k00001")?;
            store.put(b"k00001", &[1; 300])?;
            after_outside_write = Some(status(&store));
            transaction.delete(b"k00001")?;
            transaction.delete(b"k00002")
        })
        .unwrap_err();
    assert_eq!(Some(status(&store)), after_outside_write);
    assert_bound_covers(&store, "after conflict");
}

// A run that cannot be read fails the batch before anything is appended; the
// store stays usable for writes whose previous version needs no run read.
#[test]
fn a_failed_release_lookup_fails_the_batch_before_the_append() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = reserved_store(&path, true);
    for i in 0..50_u32 {
        store.put(format!("n{i:05}").as_bytes(), &[1; 100]).unwrap();
    }
    store.publish_delta().unwrap();
    store.put(b"overlay", b"v").unwrap();
    store.set_checkpoint_block_cache_limit(0).unwrap();
    for entry in std::fs::read_dir(&path).unwrap() {
        let entry = entry.unwrap().path();
        if entry.extension().is_some_and(|e| e == "emda-run") {
            let length = std::fs::metadata(&entry).unwrap().len();
            std::fs::write(&entry, vec![0; length as usize]).unwrap();
        }
    }
    let before = (status(&store), used(&store));
    let error = store
        .write_batch(&[
            BatchOperation::Put {
                key: b"overlay",
                value: b"w",
            },
            BatchOperation::Delete { key: b"n00025" },
        ])
        .unwrap_err();
    assert_eq!(error.kind(), io::ErrorKind::InvalidData, "{error}");
    assert_eq!((status(&store), used(&store)), before);
    store
        .write_batch(&[BatchOperation::Put {
            key: b"overlay",
            value: b"w",
        }])
        .unwrap();
}

#[test]
fn overlay_overwrites_keep_inline_base_bytes_reserved_until_fold() {
    for grouped in [false, true] {
        let root = tempfile::tempdir().unwrap();
        let path = managed(root.path());
        let store = reserved_store(&path, true);
        store.set_delta_inline_values(true).unwrap();
        store.set_delta_group_commit(grouped).unwrap();
        let small = vec![1; crate::checkpoint::inline_threshold()];
        let large = vec![2; small.len() + 1];
        for i in 0..32u32 {
            store.put(&i.to_le_bytes(), &small).unwrap();
        }
        store.publish_delta().unwrap();
        store.fold_deltas_into_base().unwrap();
        store.put(b"another-run", b"x").unwrap();
        store.publish_delta().unwrap();
        for i in 0..32u32 {
            let key = i.to_le_bytes();
            if grouped {
                store
                    .write_point_detailed_until(
                        crate::BatchOperation::Put {
                            key: &key,
                            value: &large,
                        },
                        std::time::Instant::now() + std::time::Duration::from_secs(10),
                    )
                    .unwrap();
            } else {
                store.put(&key, &large).unwrap();
            }
        }
        let bound = store.fold_part_of(&store.read().unwrap()).unwrap();
        store.fold_deltas_into_base().unwrap();
        assert!(store.read().unwrap().view.base.file_bytes() <= bound);
        drop(store);
        let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        for i in 0..32u32 {
            assert_eq!(
                reopened.get(&i.to_le_bytes()).unwrap().as_deref(),
                Some(large.as_slice())
            );
        }
    }
}

#[test]
fn reserve_tracks_verified_base_across_runs_fold_reopen_and_overlay() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = reserved_store(&path, true);
    let initial = exact_live(&store);
    assert_eq!(
        store.read().unwrap().view.base.verified_live_size(),
        initial
    );
    store.set_delta_inline_values(true).unwrap();
    for len in [0, 1, 63, 64, 65, 1024] {
        store
            .put(format!("value-{len}").as_bytes(), &vec![42; len])
            .unwrap();
    }
    store.delete(b"k00000").unwrap();
    store.put(b"k00001", &[7; 100]).unwrap();
    store.publish_delta().unwrap();
    let merged = exact_live(&store);
    assert_ne!(initial, merged);
    {
        let state = store.read().unwrap();
        assert!(!state.view.deltas.is_empty());
        assert_eq!(state.view.base.verified_live_size(), initial);
        assert_eq!(store.live_bound_locked(&state, true).unwrap(), merged);
    }
    store.fold_deltas_into_base().unwrap();
    assert_eq!(store.read().unwrap().view.base.verified_live_size(), merged);
    store.put(b"k00001", b"new").unwrap();
    store.delete(b"value-65").unwrap();
    drop(store);
    let store = reserved_store(&path, true);
    let state = store.read().unwrap();
    assert!(state.view.deltas.is_empty());
    assert_eq!(state.view.base.verified_live_size(), merged);
    assert_eq!(
        store.live_bound_locked(&state, true).unwrap(),
        store.live_bound_locked(&state, false).unwrap()
    );
    // A shadowed base entry stays reserved until the next merge.
    assert_eq!(
        store.live_bound_locked(&state, true).unwrap(),
        merged.add(LiveSize::put(6, 3))
    );
}

#[test]
fn buffered_reserve_rechecks_the_last_base_block_before_reusing_totals() {
    use std::os::unix::fs::FileExt;

    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let state = store.read().unwrap();
    assert!(state.view.deltas.is_empty());
    let expected = state.view.base.verified_live_size();
    assert_eq!(store.live_bound_locked(&state, false).unwrap(), expected);
    let file = std::fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open(path.join("managed.emda-cp"))
        .unwrap();
    // Last payload byte, immediately before the 32-byte file digest.
    let at = file.metadata().unwrap().len() - 33;
    let mut original = [0];
    file.read_exact_at(&mut original, at).unwrap();
    file.write_all_at(&[original[0] ^ 1], at).unwrap();
    assert_eq!(
        store.live_bound_locked(&state, false).unwrap_err().kind(),
        io::ErrorKind::InvalidData
    );
    file.write_all_at(&original, at).unwrap();
    assert_eq!(store.live_bound_locked(&state, false).unwrap(), expected);
}

#[test]
fn overlap_quota_late_append_and_retry() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    store.put(b"base", b"first").unwrap();
    store.publish_delta().unwrap();
    let value = vec![0x41; 8 << 20];
    for _ in 0..7 {
        store.put(b"hot", &value).unwrap();
    }
    let old = std::fs::read(path.join("checkpoint.selection")).unwrap();
    let limit = used(&store) + 100;
    store.set_delta_quota(Some(limit + 65536)).unwrap();
    for pass in 0..2 {
        let result = store.overlap(
            || false,
            || {
                assert_eq!(pass, 0, "preflight should reject before replay");
                assert_eq!(store.delta_quota_status().unwrap().reserved_bytes, 0);
                store.set_delta_quota(Some(limit)).unwrap();
                store.put(b"hot", b"new").unwrap();
                store.delete(b"base").unwrap();
                assert!(is_quota(&store.put(b"refused", &[1; 101]).unwrap_err()));
            },
        );
        assert!(is_quota(&result.unwrap_err()));
        assert!(store.read().unwrap().prefix_hash.is_some());
        assert_eq!(
            std::fs::read(path.join("checkpoint.selection")).unwrap(),
            old
        );
        assert!(used(&store) <= limit);
        assert_eq!(store.delta_quota_status().unwrap().reserved_bytes, 0);
        assert_eq!(store.get(b"hot").unwrap().unwrap(), b"new");
        assert_eq!(store.get(b"base").unwrap(), None);
        assert_eq!(store.get(b"refused").unwrap(), None);
    }
    store.set_delta_quota(Some(limit + 65536)).unwrap();
    store.overlap(|| false, || {}).unwrap();
    assert_ne!(
        std::fs::read(path.join("checkpoint.selection")).unwrap(),
        old
    );
    assert_eq!(store.delta_quota_status().unwrap().reserved_bytes, 0);
    drop(store);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(store.get(b"hot").unwrap().unwrap(), b"new");
    assert_eq!(store.get(b"base").unwrap(), None);
    assert_eq!(store.get(b"refused").unwrap(), None);
}

#[cfg(target_os = "linux")]
#[test]
#[ignore = "only on exclusive, bounded container tmpfs"]
fn overlap_enospc_after_late_append() {
    use rustix::fs::statfs;
    use std::fs;
    use std::io::Write;
    assert_eq!(
        std::env::var("EMDA_ENOSPC_CONFIRM").as_deref(),
        Ok("disposable-tmpfs-only")
    );
    let mount = std::path::Path::new("/emda-fill");
    let info = statfs(mount).unwrap();
    assert_eq!(info.f_type as i64, 0x0102_1994);
    assert_eq!(info.f_blocks * info.f_bsize as u64, 80 << 20);
    assert!(info.f_files <= 256);
    assert_eq!(fs::read_dir(mount).unwrap().count(), 0);
    for inode in [false, true] {
        let root = tempfile::tempdir_in(mount).unwrap();
        let path = managed(root.path());
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        store.set_delta_quota(Some(128 << 20)).unwrap();
        let value = vec![0x31; 8 << 20];
        for _ in 0..7 {
            store.put(b"replace", &value).unwrap();
        }
        store.put(b"preserve", b"a").unwrap();
        let old = fs::read(path.join("checkpoint.selection")).unwrap();
        let fill = tempfile::tempdir_in(root.path()).unwrap();
        let result = store.overlap(
            || false,
            || {
                store.put(b"replace", b"b").unwrap();
                store.delete(b"k00000").unwrap();
                let err = if inode {
                    (0..=256)
                        .find_map(|i| fs::File::create_new(fill.path().join(i.to_string())).err())
                        .unwrap()
                } else {
                    let mut f = fs::File::create_new(fill.path().join("fill")).unwrap();
                    (0..=1280)
                        .find_map(|_| f.write_all(&[1; 65536]).err())
                        .unwrap()
                };
                assert_eq!(err.raw_os_error(), Some(28));
            },
        );
        let err = result.unwrap_err();
        if inode {
            // Free bytes cannot predict failure to create a new run.
            assert_eq!(err.raw_os_error(), Some(28), "{err:?}");
        } else {
            // Re-admission checks free blocks before staging any file.
            assert_eq!(err.kind(), std::io::ErrorKind::StorageFull);
            assert!(err.to_string().contains("bytes of disk"), "{err:?}");
        }
        assert_eq!(fs::read(path.join("checkpoint.selection")).unwrap(), old);
        assert_eq!(store.delta_quota_status().unwrap().reserved_bytes, 0);
        assert!(!fs::read_dir(&path).unwrap().any(|p| {
            p.unwrap()
                .path()
                .extension()
                .is_some_and(|e| e == "emda-run")
        }));
        drop(fill);
        drop(store);
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        let check = |s: &CheckpointStore| {
            assert_eq!(s.get(b"replace").unwrap().unwrap(), b"b");
            assert_eq!(s.get(b"preserve").unwrap().unwrap(), b"a");
            assert_eq!(s.get(b"k00000").unwrap(), None);
        };
        check(&store);
        assert!(store.overlap(|| false, || {}).unwrap());
        assert_ne!(fs::read(path.join("checkpoint.selection")).unwrap(), old);
        drop(store);
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        check(&store);
        eprintln!(
            "inode={inode}: ENOSPC, original selection, reopen, retry and second reopen verified"
        );
    }
}
