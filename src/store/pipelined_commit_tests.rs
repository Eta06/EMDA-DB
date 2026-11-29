//! Independent writing transactions share group commits, while overlapping
//! queued writes and exclusive writers keep their ordering.
use super::*;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, mpsc};
use std::thread;
use std::time::{Duration, Instant};

struct Held {
    store: Arc<Store>,
    armed: Arc<AtomicBool>,
    started: mpsc::Receiver<()>,
    resume: mpsc::Sender<()>,
    syncs: Arc<AtomicUsize>,
}

// A store whose next group synchronization can be held open.
fn held(dir: &Path) -> Held {
    hold_sync(Store::open(dir).unwrap())
}

fn hold_sync(store: Store) -> Held {
    let armed = Arc::new(AtomicBool::new(false));
    let (started_tx, started) = mpsc::channel();
    let (resume, resume_rx) = mpsc::channel::<()>();
    let syncs = Arc::new(AtomicUsize::new(0));
    let hook_syncs = Arc::clone(&syncs);
    let hook_armed = Arc::clone(&armed);
    let resume_rx = Mutex::new(resume_rx);
    store.commits.set_sync_hook(Some(Arc::new(move || {
        hook_syncs.fetch_add(1, Ordering::Relaxed);
        if hook_armed.swap(false, Ordering::SeqCst) {
            started_tx.send(()).unwrap();
            let _ = resume_rx.lock().unwrap().recv();
        }
    })));
    Held {
        store: Arc::new(store),
        armed,
        started,
        resume,
        syncs,
    }
}

fn reserved(store: &Store) -> usize {
    store.group_commit_status().unwrap().reserved_records
}

fn wait_for_reserved(store: &Store, records: usize) {
    let deadline = Instant::now() + Duration::from_secs(10);
    while reserved(store) < records {
        assert!(
            Instant::now() < deadline,
            "{records} records never reserved"
        );
        thread::sleep(Duration::from_millis(1));
    }
}

// Starts a read-set transaction that writes `key` and holds its sync open.
fn hold_first(held: &Held, key: &'static [u8]) -> thread::JoinHandle<io::Result<()>> {
    held.armed.store(true, Ordering::SeqCst);
    let store = Arc::clone(&held.store);
    let first = thread::spawn(move || {
        store.transaction_with_read_set(|tx| {
            tx.get(key)?;
            tx.put(key, b"first")
        })
    });
    held.started.recv_timeout(Duration::from_secs(10)).unwrap();
    first
}

#[test]
fn a_disjoint_transaction_shares_the_pending_sync() {
    let dir = tempfile::tempdir().unwrap();
    let held = held(dir.path());
    let first = hold_first(&held, b"a");
    let store = Arc::clone(&held.store);
    let second = thread::spawn(move || {
        store.transaction_with_read_set(|tx| {
            tx.get(b"b")?;
            tx.scan(Some(b"m"), Some(b"z"), 16)?;
            tx.put(b"b", b"second")
        })
    });
    // The disjoint transaction validates and queues behind the first.
    wait_for_reserved(&held.store, 2);
    assert_eq!(
        held.store.get(b"b").unwrap(),
        None,
        "not visible before sync"
    );
    held.resume.send(()).unwrap();
    first.join().unwrap().unwrap();
    second.join().unwrap().unwrap();
    drop(held);
    let reopened = Store::open(dir.path()).unwrap();
    assert_eq!(reopened.get(b"a").unwrap().as_deref(), Some(&b"first"[..]));
    assert_eq!(reopened.get(b"b").unwrap().as_deref(), Some(&b"second"[..]));
}

#[test]
fn capped_writes_share_syncs_and_check_every_pending_prefix() {
    let dir = tempfile::tempdir().unwrap();
    let open = || Store::open_with_resource_limits(dir.path(), None, Some(2), Some(3)).unwrap();
    let held = hold_sync(open());
    held.store.put(b"aa", b"existing").unwrap();
    let first = hold_first(&held, b"b");
    assert!(
        held.store
            .put(b"c", b"over count")
            .unwrap_err()
            .to_string()
            .contains("configured live key limit")
    );
    let record_count = held.store.commits.pending_count(b"b");
    assert_eq!(record_count, 1);

    let wait_for_key = |key: &[u8], count| {
        let deadline = Instant::now() + Duration::from_secs(10);
        while held.store.commits.pending_count(key) != count {
            assert!(Instant::now() < deadline, "pending key {key:?}");
            thread::sleep(Duration::from_millis(1));
        }
    };
    let store = Arc::clone(&held.store);
    let overwrite = thread::spawn(move || store.put(b"b", b"overwritten"));
    wait_for_key(b"b", 2);
    let store = Arc::clone(&held.store);
    let delete = thread::spawn(move || store.delete(b"aa"));
    wait_for_key(b"aa", 1);

    assert!(
        held.store
            .put(b"wide", b"over bytes")
            .unwrap_err()
            .to_string()
            .contains("configured live key byte limit")
    );
    let store = Arc::clone(&held.store);
    let replacement = thread::spawn(move || {
        store.transaction_with_read_set(|tx| {
            tx.get(b"cc")?;
            tx.put(b"cc", b"replacement")
        })
    });
    wait_for_key(b"cc", 1);
    assert_eq!(
        held.store.get(b"aa").unwrap().as_deref(),
        Some(&b"existing"[..])
    );
    assert_eq!(held.store.get(b"b").unwrap(), None);
    assert_eq!(held.store.get(b"cc").unwrap(), None);

    held.resume.send(()).unwrap();
    for writer in [first, overwrite, delete, replacement] {
        writer.join().unwrap().unwrap();
    }
    assert_eq!(
        held.syncs.load(Ordering::Relaxed),
        3,
        "initial, held, and queued group"
    );
    drop(held);
    let store = open();
    assert_eq!(store.get(b"aa").unwrap(), None);
    assert_eq!(
        store.get(b"b").unwrap().as_deref(),
        Some(&b"overwritten"[..])
    );
    assert_eq!(
        store.get(b"cc").unwrap().as_deref(),
        Some(&b"replacement"[..])
    );
}

#[test]
fn pending_batch_keys_follow_child_boundaries_until_publication() {
    use crate::BatchOperation::{Delete, Put};

    let dir = tempfile::tempdir().unwrap();
    let held = held(dir.path());
    held.armed.store(true, Ordering::SeqCst);
    let store = Arc::clone(&held.store);
    let write = thread::spawn(move || {
        store.write_batch(&[
            Put {
                key: b"x",
                value: b"longer than the key",
            },
            Put {
                key: b"prefix\0key",
                value: b"",
            },
            Delete { key: b"x" },
        ])
    });
    held.started.recv_timeout(Duration::from_secs(10)).unwrap();
    assert_eq!(held.store.commits.pending_count(b"x"), 2);
    assert_eq!(held.store.commits.pending_count(b"prefix\0key"), 1);
    assert_eq!(held.store.commits.pending_count(b"longer than the key"), 0);
    held.resume.send(()).unwrap();
    write.join().unwrap().unwrap();
    assert_eq!(held.store.commits.pending_count(b"x"), 0);
    assert_eq!(held.store.commits.pending_count(b"prefix\0key"), 0);
    assert_eq!(held.store.get(b"x").unwrap(), None);
    assert_eq!(held.store.get(b"prefix\0key").unwrap(), Some(Vec::new()));
}

#[test]
fn an_overlapping_point_or_range_conflicts_after_the_pending_write_publishes() {
    for overlap in ["point", "range", "conservative"] {
        let dir = tempfile::tempdir().unwrap();
        let held = held(dir.path());
        let first = hold_first(&held, b"k");
        let store = Arc::clone(&held.store);
        let finished = Arc::new(AtomicBool::new(false));
        let done = Arc::clone(&finished);
        let second = thread::spawn(move || {
            let result = match overlap {
                "point" => store.transaction_with_read_set(|tx| {
                    tx.get(b"k")?;
                    tx.put(b"other", b"x")
                }),
                "range" => store.transaction_with_read_set(|tx| {
                    tx.scan(Some(b"j"), Some(b"l"), 16)?;
                    tx.put(b"other", b"x")
                }),
                _ => store.transaction(|tx| {
                    tx.get(b"unrelated")?;
                    tx.put(b"other", b"x")
                }),
            };
            done.store(true, Ordering::SeqCst);
            result
        });
        // It neither queues nor returns while the overlapping write syncs.
        thread::sleep(Duration::from_millis(50));
        assert_eq!(reserved(&held.store), 1, "{overlap}");
        assert!(!finished.load(Ordering::SeqCst), "{overlap}");
        held.resume.send(()).unwrap();
        first.join().unwrap().unwrap();
        let error = second.join().unwrap().unwrap_err();
        assert!(crate::is_transaction_conflict(&error), "{overlap}: {error}");
        assert_eq!(held.store.get(b"other").unwrap(), None, "{overlap}");
        // A retry sees the published write and commits.
        held.store
            .transaction_with_read_set(|tx| {
                assert_eq!(tx.get(b"k")?.as_deref(), Some(&b"first"[..]));
                tx.put(b"other", b"x")
            })
            .unwrap();
    }
}

#[test]
fn exclusive_writers_wait_for_a_pending_transaction() {
    let dir = tempfile::tempdir().unwrap();
    let held = held(dir.path());
    held.store.put(b"counter", &0_i64.to_le_bytes()).unwrap();
    let first = hold_first(&held, b"a");
    let store = Arc::clone(&held.store);
    let increment = thread::spawn(move || store.increment_i64(b"counter", 1));
    let store = Arc::clone(&held.store);
    let exchange =
        thread::spawn(move || store.compare_exchange(b"a", Some(b"first"), Some(b"exchanged")));
    // Neither exclusive writer reaches the queue while the transaction syncs.
    thread::sleep(Duration::from_millis(50));
    assert_eq!(reserved(&held.store), 1);
    held.resume.send(()).unwrap();
    first.join().unwrap().unwrap();
    assert_eq!(increment.join().unwrap().unwrap(), 1);
    // The exchange compared against the acknowledged transaction write.
    assert!(exchange.join().unwrap().unwrap());
    assert_eq!(
        held.store.get(b"a").unwrap().as_deref(),
        Some(&b"exchanged"[..])
    );
}

#[test]
fn concurrent_disjoint_and_contended_transfers_keep_every_acknowledged_result() {
    let dir = tempfile::tempdir().unwrap();
    let store = Store::open(dir.path()).unwrap();
    for account in 0..8_u8 {
        store.put(&[b'a', account], &100_i64.to_le_bytes()).unwrap();
    }
    let committed = std::sync::atomic::AtomicUsize::new(0);
    thread::scope(|scope| {
        for client in 0..8_u8 {
            let (store, committed) = (&store, &committed);
            scope.spawn(move || {
                for round in 0..30_u8 {
                    // Half the clients use their own account pair; half share one.
                    let (from, to) = if client % 2 == 0 {
                        (client, (client + 1) % 8)
                    } else {
                        (0, 1 + round % 7)
                    };
                    loop {
                        let result = store.transaction_with_read_set(|tx| {
                            let read = |tx: &Transaction<'_>, account: u8| -> io::Result<i64> {
                                Ok(i64::from_le_bytes(
                                    tx.get(&[b'a', account])?
                                        .unwrap()
                                        .as_slice()
                                        .try_into()
                                        .unwrap(),
                                ))
                            };
                            let (a, b) = (read(tx, from)?, read(tx, to)?);
                            tx.put(&[b'a', from], &(a - 1).to_le_bytes())?;
                            tx.put(&[b'a', to], &(b + 1).to_le_bytes())
                        });
                        match result {
                            Ok(()) => break,
                            Err(error) if crate::is_transaction_conflict(&error) => {}
                            Err(error) => panic!("{error}"),
                        }
                    }
                    committed.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                }
            });
        }
    });
    assert_eq!(committed.into_inner(), 240);
    drop(store);
    let reopened = Store::open(dir.path()).unwrap();
    let total: i64 = (0..8_u8)
        .map(|account| {
            i64::from_le_bytes(
                reopened
                    .get(&[b'a', account])
                    .unwrap()
                    .unwrap()
                    .as_slice()
                    .try_into()
                    .unwrap(),
            )
        })
        .sum();
    assert_eq!(total, 800);
}

#[test]
fn a_read_only_transaction_that_finds_the_index_busy_still_commits() {
    let dir = tempfile::tempdir().unwrap();
    let store = Arc::new(Store::open(dir.path()).unwrap());
    store.put(b"k", b"v").unwrap();
    // Holding the index lock at commit sends a read-only transaction down
    // the commit path, which must not build an empty batch
    // (run 45858214220).
    let (ready_tx, ready) = mpsc::channel();
    let (resume, resume_rx) = mpsc::channel::<()>();
    let reading = Arc::clone(&store);
    let reader = thread::spawn(move || {
        reading.transaction_with_read_set(|tx| {
            let value = tx.get(b"k")?.unwrap();
            ready_tx.send(()).unwrap();
            resume_rx.recv().unwrap();
            Ok(value)
        })
    });
    ready.recv_timeout(Duration::from_secs(10)).unwrap();
    let index = store.inner.write().unwrap();
    resume.send(()).unwrap();
    thread::sleep(Duration::from_millis(50));
    drop(index);
    assert_eq!(reader.join().unwrap().unwrap(), b"v");
}

#[test]
fn transactions_queue_behind_a_pending_atomic_and_conflict_on_its_key() {
    let dir = tempfile::tempdir().unwrap();
    let held = held(dir.path());
    // The increment downgrades to shared access once queued, then syncs.
    held.armed.store(true, Ordering::SeqCst);
    let store = Arc::clone(&held.store);
    let atomic = thread::spawn(move || store.increment_i64(b"n", 5));
    held.started.recv_timeout(Duration::from_secs(10)).unwrap();

    let store = Arc::clone(&held.store);
    let disjoint = thread::spawn(move || {
        store.transaction_with_read_set(|tx| {
            tx.get(b"other")?;
            tx.put(b"other", b"joined")
        })
    });
    // A disjoint transaction validates and queues behind the atomic.
    wait_for_reserved(&held.store, 2);

    let store = Arc::clone(&held.store);
    let finished = Arc::new(AtomicBool::new(false));
    let done = Arc::clone(&finished);
    let overlapping = thread::spawn(move || {
        let result = store.transaction_with_read_set(|tx| {
            tx.get(b"n")?;
            tx.put(b"copy", b"x")
        });
        done.store(true, Ordering::SeqCst);
        result
    });
    // A transaction that read the atomic's key neither queues nor returns.
    thread::sleep(Duration::from_millis(50));
    assert_eq!(reserved(&held.store), 2);
    assert!(!finished.load(Ordering::SeqCst));
    assert_eq!(
        held.store.get(b"n").unwrap(),
        None,
        "not visible before sync"
    );

    held.resume.send(()).unwrap();
    assert_eq!(atomic.join().unwrap().unwrap(), 5);
    disjoint.join().unwrap().unwrap();
    let error = overlapping.join().unwrap().unwrap_err();
    assert!(crate::is_transaction_conflict(&error), "{error}");
    assert_eq!(held.store.get(b"copy").unwrap(), None);
    drop(held);
    let reopened = Store::open(dir.path()).unwrap();
    assert_eq!(
        reopened.get(b"n").unwrap().as_deref(),
        Some(&5i64.to_le_bytes()[..])
    );
    assert_eq!(
        reopened.get(b"other").unwrap().as_deref(),
        Some(&b"joined"[..])
    );
}
