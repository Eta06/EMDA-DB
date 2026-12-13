use super::*;
use crate::{BatchOperation, MutationFailure, Store};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::Barrier;

type Model = HashMap<Vec<u8>, Option<Vec<u8>>>;

fn managed(root: &Path) -> PathBuf {
    let path = root.join("store");
    let store = Store::open(&path).unwrap();
    store.put(b"base", b"base").unwrap();
    let digest = store.checkpoint_to(path.join("initial.emda-cp")).unwrap();
    drop(store);
    CheckpointStore::open(&path, path.join("initial.emda-cp"), &digest)
        .unwrap()
        .rollover_managed(path.join("managed.emda-cp"))
        .unwrap();
    std::fs::canonicalize(path).unwrap()
}

fn open(path: &Path) -> Arc<CheckpointStore> {
    let store = CheckpointStore::open_managed_with_deltas(path).unwrap();
    store.set_delta_group_commit(true).unwrap();
    Arc::new(store)
}

fn soon() -> Instant {
    Instant::now() + Duration::from_secs(30)
}

fn put(store: &CheckpointStore, key: &[u8], value: &[u8], deadline: Instant) -> Outcome {
    store.write_point_detailed_until(BatchOperation::Put { key, value }, deadline)
}

fn delete(store: &CheckpointStore, key: &[u8], deadline: Instant) -> Outcome {
    store.write_point_detailed_until(BatchOperation::Delete { key }, deadline)
}

// Each writer owns `keys` keys and writes rounds in order: round r writes key
// r % keys, deleting it every fifth round. Returns the last acknowledged
// state of every key, or the first failure.
fn writer(
    store: &CheckpointStore,
    id: usize,
    rounds: usize,
    keys: usize,
) -> (Model, Option<MutationFailure>) {
    let mut model = HashMap::new();
    for round in 0..rounds {
        let key = format!("w{id:02}-{:03}", round % keys).into_bytes();
        let value = format!("{id}:{round}").into_bytes();
        let outcome = if round % 5 == 4 {
            delete(store, &key, soon()).map(|()| None)
        } else {
            put(store, &key, &value, soon()).map(|()| Some(value))
        };
        match outcome {
            Ok(value) => {
                model.insert(key, value);
            }
            Err(failure) => return (model, Some(failure)),
        }
    }
    (model, None)
}

fn check(store: &CheckpointStore, model: &Model) {
    for (key, value) in model {
        assert_eq!(
            &store.get(key).unwrap(),
            value,
            "{}",
            String::from_utf8_lossy(key)
        );
    }
}

#[test]
fn concurrent_point_writes_share_syncs_and_keep_queue_order() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = open(&path);
    let barrier = Barrier::new(16);
    let models: Vec<_> = std::thread::scope(|scope| {
        let handles: Vec<_> = (0..16)
            .map(|id| {
                let (store, barrier) = (&store, &barrier);
                scope.spawn(move || {
                    barrier.wait();
                    writer(store, id, 200, 7)
                })
            })
            .collect();
        handles.into_iter().map(|h| h.join().unwrap()).collect()
    });
    let mut model = HashMap::new();
    for (part, failure) in models {
        assert!(failure.is_none(), "{failure:?}");
        model.extend(part);
    }
    let status = store.delta_group_commit_status();
    assert!(status.enabled);
    assert_eq!(status.grouped_records + status.single_commits, 3_200);
    assert!(status.largest_group > 1, "{status:?}");
    assert!(status.group_syncs < status.grouped_records, "{status:?}");
    check(&store, &model);
    drop(store);
    check(&open(&path), &model);
}

#[test]
fn repeated_keys_in_one_group_keep_the_last_write() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = open(&path);
    // Hold the leader before its append so later writers queue behind it.
    let (entered, wait) = std::sync::mpsc::channel();
    let (release, resume) = std::sync::mpsc::channel::<()>();
    let resume = Mutex::new(resume);
    *store.delta_capacity.group.before_append.lock().unwrap() = Some(Box::new(move |_| {
        let _ = entered.send(());
        let _ = resume.lock().unwrap().recv_timeout(Duration::from_secs(10));
        Ok(())
    }));
    std::thread::scope(|scope| {
        let first = scope.spawn(|| put(&store, b"other", b"0", soon()));
        wait.recv().unwrap();
        // Queue order: put 1, put 2, delete, put 3, all of one key.
        let mut handles = Vec::new();
        for step in 0..4 {
            let store = &store;
            handles.push(scope.spawn(move || match step {
                2 => delete(store, b"same", soon()),
                _ => put(store, b"same", format!("{step}").as_bytes(), soon()),
            }));
            let queued = step + 1;
            let deadline = Instant::now() + Duration::from_secs(10);
            while store.delta_capacity.group.lock().entries.len() < queued {
                assert!(Instant::now() < deadline);
                std::thread::yield_now();
            }
        }
        release.send(()).unwrap();
        first.join().unwrap().unwrap();
        wait.recv().unwrap();
        release.send(()).unwrap();
        for handle in handles {
            handle.join().unwrap().unwrap();
        }
    });
    let status = store.delta_group_commit_status();
    assert_eq!(status.largest_group, 4, "{status:?}");
    assert_eq!(store.get(b"same").unwrap().as_deref(), Some(&b"3"[..]));
    *store.delta_capacity.group.before_append.lock().unwrap() = None;
    drop(store);
    assert_eq!(
        open(&path).get(b"same").unwrap().as_deref(),
        Some(&b"3"[..])
    );
}

#[test]
fn group_charges_each_overlay_slot_once_and_preserves_single_record_bytes() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = open(&path);
    put(&store, b"old", b"initial", soon()).unwrap();
    let large = vec![0xab; 64 * 1024];
    let long_key = [0xff; record::MAX_KEY];
    let operations: &[(Operation, &[u8], &[u8])] = &[
        (Operation::Delete, b"missing", b""),
        (Operation::Put, b"old", &large),
        (Operation::Put, b"missing", b""),
        (Operation::Delete, b"old", b""),
        (Operation::Put, &long_key, &large),
        (Operation::Delete, b"missing", b""),
        (Operation::Put, b"old", b"final"),
    ];
    let mut expected = std::fs::read(path.join("records.log")).unwrap();
    let mut pending = VecDeque::new();
    for &(operation, key, value) in operations {
        let bytes = record::encode(operation, key, value).unwrap();
        expected.extend_from_slice(&bytes);
        pending.push_back(Arc::new(Request {
            operation,
            key: key.to_vec(),
            value: value.to_vec(),
            deadline: soon(),
            length: bytes.len(),
            alone: AtomicBool::new(false),
            result: Mutex::new(None),
        }));
    }
    let requests = pending.clone();
    store.commit_group(store.write().unwrap(), &mut pending);
    assert!(pending.is_empty());
    for request in requests {
        request.take().unwrap().unwrap();
    }
    assert_eq!(
        store.delta_group_commit_status().largest_group,
        operations.len() as u64
    );
    assert_eq!(
        store.state.read().unwrap().overlay_key_bytes,
        3 + 7 + long_key.len()
    );
    assert!(std::fs::read(path.join("records.log")).unwrap() == expected);
    drop(store);
    let reopened = open(&path);
    assert_eq!(
        reopened.get(b"old").unwrap().as_deref(),
        Some(&b"final"[..])
    );
    assert_eq!(reopened.get(b"missing").unwrap(), None);
    assert_eq!(reopened.get(&long_key).unwrap(), Some(large));
}

#[test]
fn an_expired_deadline_is_refused_before_the_append() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = open(&path);
    let log = store.log.len().unwrap();
    match put(&store, b"late", b"v", Instant::now()) {
        Err(MutationFailure::Rejected(error)) => {
            assert_eq!(error.kind(), io::ErrorKind::TimedOut)
        }
        other => panic!("{other:?}"),
    }
    assert_eq!(store.log.len().unwrap(), log);
    assert_eq!(store.get(b"late").unwrap(), None);
    put(&store, b"later", b"v", soon()).unwrap();
}

#[test]
fn a_failed_group_append_leaves_every_record_unknown_and_poisons() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = open(&path);
    put(&store, b"acknowledged", b"v", soon()).unwrap();
    let (entered, wait) = std::sync::mpsc::channel();
    let (release, resume) = std::sync::mpsc::channel::<()>();
    let resume = Mutex::new(resume);
    *store.delta_capacity.group.before_append.lock().unwrap() = Some(Box::new(move |records| {
        let _ = entered.send(records);
        let _ = resume.lock().unwrap().recv_timeout(Duration::from_secs(10));
        Err(io::Error::other("injected group append failure"))
    }));
    let outcomes = std::thread::scope(|scope| {
        let first = scope.spawn(|| put(&store, b"g0", b"v", soon()));
        assert_eq!(wait.recv().unwrap(), 1);
        let rest: Vec<_> = (1..4)
            .map(|n| {
                let store = &store;
                scope.spawn(move || put(store, format!("g{n}").as_bytes(), b"v", soon()))
            })
            .collect();
        let deadline = Instant::now() + Duration::from_secs(10);
        while store.delta_capacity.group.lock().entries.len() < 3 {
            assert!(Instant::now() < deadline);
            std::thread::yield_now();
        }
        release.send(()).unwrap();
        let mut outcomes = vec![first.join().unwrap()];
        outcomes.extend(rest.into_iter().map(|h| h.join().unwrap()));
        outcomes
    });
    assert!(matches!(
        outcomes[0],
        Err(MutationFailure::OutcomeUnknown(_))
    ));
    // The queued records are refused by the poisoned store, never appended.
    for outcome in &outcomes[1..] {
        assert!(
            matches!(outcome, Err(MutationFailure::Rejected(_))),
            "{outcome:?}"
        );
    }
    assert_eq!(store.delta_group_commit_status().failed_groups, 1);
    *store.delta_capacity.group.before_append.lock().unwrap() = None;
    drop(store);
    let reopened = open(&path);
    assert_eq!(
        reopened.get(b"acknowledged").unwrap().as_deref(),
        Some(&b"v"[..])
    );
    for n in 0..4 {
        assert_eq!(reopened.get(format!("g{n}").as_bytes()).unwrap(), None);
    }
}

#[test]
fn groups_end_at_maintenance_and_quota_refusals_keep_acknowledged_writes() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = open(&path);
    let worker = CheckpointStore::start_delta_maintenance_worker(&store).unwrap();
    // More distinct keys than the overlay holds: groups must stop where a
    // run is published, while the worker merges and folds concurrently.
    let models: Vec<_> = std::thread::scope(|scope| {
        let handles: Vec<_> = (0..16)
            .map(|id| {
                let store = &store;
                scope.spawn(move || writer(store, id, 1_400, 1_400))
            })
            .collect();
        handles.into_iter().map(|h| h.join().unwrap()).collect()
    });
    let mut model = HashMap::new();
    for (part, failure) in models {
        assert!(failure.is_none(), "{failure:?}");
        model.extend(part);
    }
    let status = store.delta_group_commit_status();
    assert!(status.single_commits > 0, "{status:?}");
    assert!(store.delta_runs().unwrap() > 0 || worker.status().folds > 0);
    check(&store, &model);
    // A quota just above current usage: groups shrink to what fits; every
    // refusal is before submission and acknowledged writes stay.
    let used = store.log.len().unwrap()
        + crate::checkpoint_store::delta_quota::file_bytes(&store.path, true).unwrap();
    store.set_delta_quota(Some(used + 20_000)).unwrap();
    let results: Vec<_> = std::thread::scope(|scope| {
        let handles: Vec<_> = (0..16)
            .map(|id| {
                let store = &store;
                scope.spawn(move || {
                    let mut acked = Vec::new();
                    for n in 0..200 {
                        let key = format!("q{id:02}-{n:03}").into_bytes();
                        match put(store, &key, &[7; 100], soon()) {
                            Ok(()) => acked.push(key),
                            Err(MutationFailure::Rejected(_)) => {}
                            Err(other) => panic!("{other:?}"),
                        }
                    }
                    acked
                })
            })
            .collect();
        handles.into_iter().map(|h| h.join().unwrap()).collect()
    });
    let acked: Vec<_> = results.into_iter().flatten().collect();
    assert!(!acked.is_empty() && acked.len() < 3_200, "{}", acked.len());
    let quota = store.delta_quota_status().unwrap();
    assert!(quota.log_bytes + quota.file_bytes <= quota.limit.unwrap());
    drop(worker);
    for key in &acked {
        model.insert(key.clone(), Some(vec![7; 100]));
    }
    check(&store, &model);
    drop(store);
    check(&open(&path), &model);
}

#[test]
fn stopping_the_worker_and_dropping_the_store_drains_the_queue() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = open(&path);
    let worker = CheckpointStore::start_delta_maintenance_worker(&store).unwrap();
    let barrier = Barrier::new(9);
    let models: Vec<_> = std::thread::scope(|scope| {
        let handles: Vec<_> = (0..8)
            .map(|id| {
                let (store, barrier) = (&store, &barrier);
                scope.spawn(move || {
                    barrier.wait();
                    writer(store, id, 300, 50)
                })
            })
            .collect();
        barrier.wait();
        // Shutdown begins while writers are queued: the worker stops and
        // joins; queued writers still finish through the group.
        drop(worker);
        handles.into_iter().map(|h| h.join().unwrap()).collect()
    });
    let mut model = HashMap::new();
    for (part, failure) in models {
        assert!(failure.is_none(), "{failure:?}");
        model.extend(part);
    }
    {
        let queue = store.delta_capacity.group.lock();
        assert!(queue.entries.is_empty() && !queue.leader);
        assert_eq!((queue.records, queue.bytes), (0, 0));
    }
    drop(store);
    check(&open(&path), &model);
}

// Process termination during grouped writes. The running OS keeps its
// caches, so this is not a power-loss simulation.
#[test]
fn sigkill_during_grouped_writes_keeps_every_acknowledged_write() {
    use std::io::{BufRead, Write};
    use std::process::{Command, Stdio};
    const CHILD: &str = "EMDA_GROUP_SIGKILL_CHILD";
    const WRITERS: usize = 8;
    const KEYS: usize = 16;
    let op = |id: usize, round: usize| {
        let key = format!("w{id:02}-{:03}", round % KEYS).into_bytes();
        let value = (round % 5 != 4).then(|| format!("{id}:{round}").into_bytes());
        (key, value)
    };
    if let Some(path) = std::env::var_os(CHILD) {
        let store = open(Path::new(&path));
        let _worker = CheckpointStore::start_delta_maintenance_worker(&store).unwrap();
        let stdout = Mutex::new(std::io::stdout());
        std::thread::scope(|scope| {
            for id in 0..WRITERS {
                let (store, stdout) = (&store, &stdout);
                scope.spawn(move || {
                    for round in 0..usize::MAX {
                        let (key, value) = op(id, round);
                        let outcome = match &value {
                            Some(value) => put(store, &key, value, soon()),
                            None => delete(store, &key, soon()),
                        };
                        outcome.unwrap();
                        let mut out = stdout.lock().unwrap();
                        writeln!(out, "{id} {round}").unwrap();
                        out.flush().unwrap();
                    }
                });
            }
        });
        unreachable!();
    }
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let mut child = Command::new(std::env::current_exe().unwrap())
        .args([
            "--exact",
            "checkpoint_store::commit::group::tests::sigkill_during_grouped_writes_keeps_every_acknowledged_write",
            "--nocapture",
            "--test-threads=1",
        ])
        .env(CHILD, &path)
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    let mut last = [None::<usize>; WRITERS];
    let mut acks = 0;
    let mut lines = std::io::BufReader::new(child.stdout.take().unwrap()).lines();
    while acks < 3_000 {
        let Some(Ok(line)) = lines.next() else { break };
        let Some((id, round)) = line.split_once(' ') else {
            continue;
        };
        let (Ok(id), Ok(round)) = (id.parse::<usize>(), round.parse::<usize>()) else {
            continue;
        };
        last[id] = Some(round);
        acks += 1;
    }
    child.kill().unwrap();
    child.wait().unwrap();
    // Acknowledgements printed after the kill decision are still durable.
    for line in lines.map_while(Result::ok) {
        if let Some((id, round)) = line.split_once(' ') {
            if let (Ok(id), Ok(round)) = (id.parse::<usize>(), round.parse::<usize>()) {
                last[id] = Some(round);
            }
        }
    }
    assert!(acks >= 3_000, "child acknowledged only {acks} writes");
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let (mut in_flight_durable, mut in_flight_absent) = (0, 0);
    for (id, last) in last.iter().enumerate() {
        let last = last.expect("every writer acknowledged a write");
        // The next round may or may not be durable; nothing later exists.
        let (next_key, next_value) = op(id, last + 1);
        for slot in 0..KEYS {
            let key = format!("w{id:02}-{slot:03}").into_bytes();
            let acknowledged = (0..=last)
                .rev()
                .find(|round| round % KEYS == slot)
                .map(|round| op(id, round).1)
                .unwrap_or(None);
            let actual = store.get(&key).unwrap();
            if key == next_key && actual == next_value && actual != acknowledged {
                in_flight_durable += 1;
            } else {
                assert_eq!(actual, acknowledged, "{}", String::from_utf8_lossy(&key));
                if key == next_key && next_value != acknowledged {
                    in_flight_absent += 1;
                }
            }
        }
    }
    eprintln!(
        "sigkill: {acks} acknowledged before kill; in flight: {in_flight_durable} durable, {in_flight_absent} absent"
    );
}
