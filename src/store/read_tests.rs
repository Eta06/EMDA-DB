//! Concurrency tests for reads of immutable log records.
use super::*;
use crate::log_io::LogIo;
use std::io::Write;
use std::os::unix::fs::FileExt;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, mpsc};
use std::thread;
use std::time::Duration;

struct BlockingReadIo {
    file: File,
    armed: Arc<AtomicBool>,
    fail_after_append: Option<Arc<AtomicBool>>,
    started: mpsc::Sender<()>,
    resume: Mutex<mpsc::Receiver<()>>,
}

impl LogIo for BlockingReadIo {
    fn len(&self) -> io::Result<u64> {
        Ok(self.file.metadata()?.len())
    }

    fn read_exact_at(&self, buffer: &mut [u8], offset: u64) -> io::Result<()> {
        if self.armed.swap(false, Ordering::SeqCst) {
            self.started.send(()).map_err(io::Error::other)?;
            self.resume
                .lock()
                .unwrap()
                .recv()
                .map_err(io::Error::other)?;
        }
        FileExt::read_exact_at(&self.file, buffer, offset)
    }

    fn append_all(&self, bytes: &[u8]) -> io::Result<()> {
        let mut file = &self.file;
        file.write_all(bytes)?;
        if self
            .fail_after_append
            .as_ref()
            .is_some_and(|armed| armed.swap(false, Ordering::SeqCst))
        {
            return Err(io::Error::other("injected error after complete append"));
        }
        Ok(())
    }

    fn sync_data(&self) -> io::Result<()> {
        self.file.sync_data()
    }
}

#[test]
fn blocked_read_does_not_block_a_write_and_observes_its_original_value() {
    let dir = tempfile::tempdir().unwrap();
    let armed = Arc::new(AtomicBool::new(false));
    let (started_tx, started_rx) = mpsc::channel();
    let (resume_tx, resume_rx) = mpsc::channel();
    let store = Arc::new(
        Store::open_using(dir.path(), |path, _| {
            let file = OpenOptions::new()
                .read(true)
                .append(true)
                .create(true)
                .open(path.join("records.log"))?;
            File::open(path)?.sync_all()?;
            Log::from_io(Box::new(BlockingReadIo {
                file,
                armed: Arc::clone(&armed),
                fail_after_append: None,
                started: started_tx,
                resume: Mutex::new(resume_rx),
            }))
        })
        .unwrap(),
    );
    store.put(b"key", b"old").unwrap();
    armed.store(true, Ordering::SeqCst);
    let reading = Arc::clone(&store);
    let reader = thread::spawn(move || reading.get(b"key"));
    started_rx.recv_timeout(Duration::from_secs(10)).unwrap();

    let writing = Arc::clone(&store);
    let (done_tx, done_rx) = mpsc::channel();
    let writer = thread::spawn(move || {
        let _ = done_tx.send(writing.put(b"key", b"new"));
    });
    let completed_while_read_blocked = done_rx.recv_timeout(Duration::from_secs(3));
    // Always release both workers before asserting, including on the old path.
    resume_tx.send(()).unwrap();
    let old_value = reader.join().unwrap().unwrap();
    writer.join().unwrap();
    completed_while_read_blocked
        .expect("a blocked value read held up the writer")
        .unwrap();
    assert_eq!(old_value.as_deref(), Some(&b"old"[..]));
    assert_eq!(store.get(b"key").unwrap().as_deref(), Some(&b"new"[..]));
    drop(store);
    assert_eq!(
        crate::test_support::retry_lock(|| Store::open(dir.path()))
            .unwrap()
            .get(b"key")
            .unwrap()
            .as_deref(),
        Some(&b"new"[..])
    );
}

#[test]
fn streamed_compare_exchange_rechecks_after_concurrent_writes() {
    let old = vec![b'x'; crate::recovery::RECOVERY_READ_BUFFER_BYTES + 1];
    for (write_key, expected, matches, fail_after_append) in [
        (b"other".as_slice(), old.clone(), true, false),
        (b"key".as_slice(), old.clone(), false, false),
        (b"key".as_slice(), b"concurrent".to_vec(), true, false),
        (b"other".as_slice(), old.clone(), false, true),
    ] {
        let root = tempfile::tempdir().unwrap();
        let armed = Arc::new(AtomicBool::new(false));
        let append_fault = Arc::new(AtomicBool::new(false));
        let (started_tx, started_rx) = mpsc::channel();
        let (resume_tx, resume_rx) = mpsc::channel();
        let store = Arc::new(
            Store::open_using(root.path(), |path, initialize| {
                let (mut log, index) = Log::open(path, initialize)?;
                let file = OpenOptions::new()
                    .read(true)
                    .append(true)
                    .open(path.join("records.log"))?;
                log.replace_io_for_test(Box::new(BlockingReadIo {
                    file,
                    armed: Arc::clone(&armed),
                    fail_after_append: Some(Arc::clone(&append_fault)),
                    started: started_tx,
                    resume: Mutex::new(resume_rx),
                }));
                Ok((log, index))
            })
            .unwrap(),
        );
        store.put(b"key", &old).unwrap();
        armed.store(true, Ordering::SeqCst);
        let comparing = Arc::clone(&store);
        let compare = thread::spawn(move || {
            comparing.compare_exchange_detailed(b"key", Some(&expected), Some(b"replaced"))
        });
        started_rx.recv_timeout(Duration::from_secs(10)).unwrap();

        append_fault.store(fail_after_append, Ordering::SeqCst);
        let writing = Arc::clone(&store);
        let (done_tx, done_rx) = mpsc::channel();
        let write = thread::spawn(move || {
            let _ = done_tx.send(writing.put_detailed(write_key, b"concurrent"));
        });
        let result = done_rx.recv_timeout(Duration::from_secs(3));
        resume_tx.send(()).unwrap();
        let comparison = compare.join().unwrap();
        write.join().unwrap();
        let write = result.expect("streaming the comparison held the writer barrier");
        if fail_after_append {
            assert!(matches!(
                write,
                Err(crate::MutationFailure::OutcomeUnknown(_))
            ));
            assert!(matches!(
                comparison,
                Err(crate::MutationFailure::Rejected(_))
            ));
            assert!(store.get(b"key").is_err());
        } else {
            write.unwrap();
            assert_eq!(comparison.unwrap(), matches);
        }

        Arc::try_unwrap(store)
            .ok()
            .expect("workers released the fixture")
            .close_private_store()
            .unwrap();
        let reopened = Store::open(root.path()).unwrap();
        let expected = if matches {
            b"replaced".as_slice()
        } else if write_key == b"key" {
            b"concurrent".as_slice()
        } else {
            old.as_slice()
        };
        assert_eq!(reopened.get(b"key").unwrap().as_deref(), Some(expected));
        if write_key == b"other" {
            assert_eq!(
                reopened.get(b"other").unwrap().as_deref(),
                Some(b"concurrent".as_slice())
            );
        }
    }
}

#[test]
fn expired_snapshot_reaping_does_not_interrupt_a_blocked_read() {
    use std::time::Instant;
    let dir = tempfile::tempdir().unwrap();
    let armed = Arc::new(AtomicBool::new(false));
    let (started_tx, started_rx) = mpsc::channel();
    let (resume_tx, resume_rx) = mpsc::channel();
    let store = Store::open_using(dir.path(), |path, _| {
        let file = OpenOptions::new()
            .read(true)
            .append(true)
            .create(true)
            .open(path.join("records.log"))?;
        File::open(path)?.sync_all()?;
        Log::from_io(Box::new(BlockingReadIo {
            file,
            armed: Arc::clone(&armed),
            fail_after_append: None,
            started: started_tx,
            resume: Mutex::new(resume_rx),
        }))
    })
    .unwrap();
    store.put(b"key", b"old").unwrap();
    let deadline = Instant::now() + Duration::from_secs(1);
    let snapshot = store.snapshot_until(1, 3, deadline).unwrap();
    armed.store(true, Ordering::SeqCst);
    thread::scope(|scope| {
        let reader = scope.spawn(|| snapshot.get(b"key"));
        let started = started_rx.recv_timeout(Duration::from_secs(10));
        if started.is_err() {
            let _ = resume_tx.send(());
            reader.join().unwrap().unwrap();
            panic!("snapshot read did not reach its I/O boundary");
        }
        thread::sleep(
            deadline.saturating_duration_since(Instant::now()) + Duration::from_millis(5),
        );
        let (reaped_tx, reaped_rx) = mpsc::channel();
        let store_ref = &store;
        let reaper = scope.spawn(move || {
            let _ = reaped_tx.send(store_ref.reap_expired_snapshots());
        });
        let before_resume = reaped_rx.recv_timeout(Duration::from_secs(1));
        resume_tx.send(()).unwrap();
        let value = reader.join().unwrap().unwrap();
        reaper.join().unwrap();
        assert_eq!(
            before_resume
                .expect("reaper waited for an active read")
                .unwrap(),
            0
        );
        assert_eq!(value.as_deref(), Some(&b"old"[..]));
    });
    assert_eq!(store.reap_expired_snapshots().unwrap(), 1);
    assert_eq!(
        snapshot.get(b"key").unwrap_err().kind(),
        io::ErrorKind::TimedOut
    );
    assert!(store.snapshot(1, 3).is_ok());
}

#[test]
fn scan_captures_locations_before_concurrent_updates_without_blocking_writes() {
    let dir = tempfile::tempdir().unwrap();
    let armed = Arc::new(AtomicBool::new(false));
    let (started_tx, started_rx) = mpsc::channel();
    let (resume_tx, resume_rx) = mpsc::channel();
    let store = Arc::new(
        Store::open_using(dir.path(), |path, _| {
            let file = OpenOptions::new()
                .read(true)
                .append(true)
                .create(true)
                .open(path.join("records.log"))?;
            File::open(path)?.sync_all()?;
            Log::from_io(Box::new(BlockingReadIo {
                file,
                armed: Arc::clone(&armed),
                fail_after_append: None,
                started: started_tx,
                resume: Mutex::new(resume_rx),
            }))
        })
        .unwrap(),
    );
    store.put(b"a", b"old-a").unwrap();
    store.put(b"b", b"old-b").unwrap();
    armed.store(true, Ordering::SeqCst);
    let reading = Arc::clone(&store);
    let reader = thread::spawn(move || reading.scan(None, None, 10));
    started_rx.recv_timeout(Duration::from_secs(10)).unwrap();
    let writing = Arc::clone(&store);
    let (done_tx, done_rx) = mpsc::channel();
    let writer = thread::spawn(move || {
        let result = writing
            .put(b"a", b"new-a")
            .and_then(|()| writing.delete(b"b"))
            .and_then(|()| writing.put(b"c", b"new-c"));
        let _ = done_tx.send(result);
    });
    let completed = done_rx.recv_timeout(Duration::from_secs(3));
    resume_tx.send(()).unwrap();
    let original = reader.join().unwrap().unwrap();
    writer.join().unwrap();
    completed
        .expect("blocked scan held the index lock")
        .unwrap();
    assert_eq!(
        original,
        vec![
            (b"a".to_vec(), b"old-a".to_vec()),
            (b"b".to_vec(), b"old-b".to_vec())
        ]
    );
    assert_eq!(
        store.scan(None, None, 10).unwrap(),
        vec![
            (b"a".to_vec(), b"new-a".to_vec()),
            (b"c".to_vec(), b"new-c".to_vec())
        ]
    );
}

#[test]
fn compaction_keeps_readers_available_and_blocks_writes_until_copy_finishes() {
    let dir = tempfile::tempdir().unwrap();
    let armed = Arc::new(AtomicBool::new(false));
    let (started_tx, started_rx) = mpsc::channel();
    let (resume_tx, resume_rx) = mpsc::channel();
    let store = Arc::new(
        Store::open_using(&dir.path().join("live"), |path, _| {
            let file = OpenOptions::new()
                .read(true)
                .append(true)
                .create(true)
                .open(path.join("records.log"))?;
            File::open(path)?.sync_all()?;
            Log::from_io(Box::new(BlockingReadIo {
                file,
                armed: Arc::clone(&armed),
                fail_after_append: None,
                started: started_tx,
                resume: Mutex::new(resume_rx),
            }))
        })
        .unwrap(),
    );
    store.put(b"key", b"old").unwrap();
    let destination = dir.path().join("copy");
    armed.store(true, Ordering::SeqCst);
    let copying = Arc::clone(&store);
    let copy_path = destination.clone();
    let copier = thread::spawn(move || copying.compact_to(copy_path));
    started_rx.recv_timeout(Duration::from_secs(10)).unwrap();
    let writing = Arc::clone(&store);
    let (done_tx, done_rx) = mpsc::channel();
    let writer = thread::spawn(move || {
        let _ = done_tx.send(writing.put(b"key", b"new"));
    });
    let reading = Arc::clone(&store);
    let (read_tx, read_rx) = mpsc::channel();
    let reader = thread::spawn(move || {
        let _ = read_tx.send(reading.get(b"key"));
    });
    let read = read_rx.recv_timeout(Duration::from_secs(3));
    let wrote_early = done_rx.recv_timeout(Duration::from_millis(100));
    resume_tx.send(()).unwrap();
    copier.join().unwrap().unwrap();
    writer.join().unwrap();
    reader.join().unwrap();
    assert_eq!(read.unwrap().unwrap().as_deref(), Some(&b"old"[..]));
    assert!(matches!(wrote_early, Err(mpsc::RecvTimeoutError::Timeout)));
    assert_eq!(store.get(b"key").unwrap().as_deref(), Some(&b"new"[..]));
    assert_eq!(
        Store::open(destination)
            .unwrap()
            .get(b"key")
            .unwrap()
            .as_deref(),
        Some(&b"old"[..])
    );
}

#[test]
fn checkpoint_keeps_readers_available_and_blocks_writes_until_publication_sync() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("source");
    let checkpoint = dir.path().join("index");
    let store = Arc::new(Store::open(&path).unwrap());
    store.put(b"key", b"old").unwrap();
    let (started_tx, started_rx) = mpsc::channel();
    let (resume_tx, resume_rx) = mpsc::channel();
    let checkpoint_store = Arc::clone(&store);
    let checkpoint_path = checkpoint.clone();
    let worker = thread::spawn(move || {
        checkpoint_store.checkpoint_to_with_sync(&checkpoint_path, |_| {
            started_tx.send(()).unwrap();
            resume_rx.recv().unwrap();
            Ok(())
        })
    });
    started_rx.recv_timeout(Duration::from_secs(10)).unwrap();
    let writer_store = Arc::clone(&store);
    let (done_tx, done_rx) = mpsc::channel();
    let writer = thread::spawn(move || {
        let _ = done_tx.send(writer_store.put(b"key", b"new"));
    });
    let reader_store = Arc::clone(&store);
    let (read_tx, read_rx) = mpsc::channel();
    let reader = thread::spawn(move || {
        let _ = read_tx.send(reader_store.get(b"key"));
    });
    let read = read_rx.recv_timeout(Duration::from_secs(3));
    let wrote_early = done_rx.recv_timeout(Duration::from_millis(100));
    resume_tx.send(()).unwrap();
    let token = worker.join().unwrap().unwrap();
    writer.join().unwrap();
    reader.join().unwrap();
    assert_eq!(read.unwrap().unwrap().as_deref(), Some(&b"old"[..]));
    assert!(matches!(wrote_early, Err(mpsc::RecvTimeoutError::Timeout)));
    assert_eq!(store.get(b"key").unwrap().as_deref(), Some(&b"new"[..]));
    drop(store);
    // The new record is in the tail and must be replayed from the checkpoint.
    assert_eq!(
        crate::test_support::diagnose_lock(
            &path,
            "checkpoint reader reopen",
            Store::open_with_checkpoint(&path, &checkpoint, &token)
        )
        .unwrap()
        .get(b"key")
        .unwrap()
        .as_deref(),
        Some(&b"new"[..])
    );
}

#[test]
fn direct_read_admission_counts_blocked_io_and_does_not_block_writes() {
    let dir = tempfile::tempdir().unwrap();
    let armed = Arc::new(AtomicBool::new(false));
    let (started_tx, started_rx) = mpsc::channel();
    let (resume_tx, resume_rx) = mpsc::channel();
    let mut initial = Store::open_using(dir.path(), |path, _| {
        let file = OpenOptions::new()
            .read(true)
            .append(true)
            .create(true)
            .open(path.join("records.log"))?;
        File::open(path)?.sync_all()?;
        Log::from_io(Box::new(BlockingReadIo {
            file,
            armed: Arc::clone(&armed),
            fail_after_append: None,
            started: started_tx,
            resume: Mutex::new(resume_rx),
        }))
    })
    .unwrap();
    initial.enable_direct_read_limit(1).unwrap();
    let store = Arc::new(initial);
    store.put(b"key", b"old").unwrap();
    armed.store(true, Ordering::SeqCst);
    let reading = Arc::clone(&store);
    let reader = thread::spawn(move || reading.get(b"key"));
    if started_rx.recv_timeout(Duration::from_secs(10)).is_err() {
        let _ = resume_tx.send(());
        reader.join().unwrap().unwrap();
        panic!("reader did not reach its I/O boundary");
    }
    let status = store.direct_read_status();
    let lowering = store.set_active_direct_read_limit(0);
    let get = store.get(b"key");
    let many = store.get_many(&[b"key"]);
    let scan = store.scan(None, None, 1);
    let increment = store.increment_i64(b"counter", 1);
    resume_tx.send(()).unwrap();
    let value = reader.join().unwrap().unwrap();
    assert_eq!((status.limit, status.active), (Some(1), Some(1)));
    assert_eq!(lowering.unwrap_err().kind(), io::ErrorKind::WouldBlock);
    assert_eq!(get.unwrap_err().kind(), io::ErrorKind::WouldBlock);
    assert_eq!(many.unwrap_err().kind(), io::ErrorKind::WouldBlock);
    assert_eq!(scan.unwrap_err().kind(), io::ErrorKind::WouldBlock);
    assert_eq!(increment.unwrap(), 1);
    assert_eq!(value.as_deref(), Some(&b"old"[..]));
    assert_eq!(store.direct_read_status().active, Some(0));
    assert_eq!(store.get(b"key").unwrap().as_deref(), Some(&b"old"[..]));
}

#[test]
fn snapshot_reads_can_share_direct_admission() {
    let root = tempfile::tempdir().unwrap();
    let mut store = Store::open(root.path()).unwrap();
    store.put(b"key", b"old").unwrap();
    store.enable_direct_read_limit(0).unwrap();
    assert_eq!(
        store.snapshot(4, 64).unwrap().get(b"key").unwrap(),
        Some(b"old".to_vec())
    );

    store.enable_direct_and_snapshot_read_limit(1).unwrap();
    let mut snapshot = store.snapshot(4, 64).unwrap();
    store.put(b"key", b"new").unwrap();
    let guard = store.direct_reads.acquire().unwrap();
    assert!(store.direct_read_status().includes_snapshots);
    assert_eq!(
        snapshot.get(b"key").unwrap_err().kind(),
        io::ErrorKind::WouldBlock
    );
    assert_eq!(
        snapshot.scan(None, None, 1).unwrap_err().kind(),
        io::ErrorKind::WouldBlock
    );
    store
        .transaction(|tx| {
            assert_eq!(tx.get(b"key")?, Some(b"new".to_vec()));
            Ok(())
        })
        .unwrap();
    drop(guard);
    assert_eq!(
        snapshot.scan(None, None, 1).unwrap(),
        vec![(b"key".to_vec(), b"old".to_vec())]
    );
    snapshot.cancel();
    assert!(snapshot.get(b"key").is_err());
    assert_eq!(store.direct_read_status().active, Some(0));
    assert_eq!(store.get(b"key").unwrap(), Some(b"new".to_vec()));
}

#[test]
fn failed_read_releases_direct_read_admission() {
    use crate::store::fault_tests::{Fault, open_fault_store};
    let root = tempfile::tempdir().unwrap();
    let fault = Arc::new(Mutex::new(None));
    let mut store = open_fault_store(&root, Arc::clone(&fault)).unwrap();
    store.put(b"key", b"value").unwrap();
    store.enable_direct_and_snapshot_read_limit(1).unwrap();
    *fault.lock().unwrap() = Some(Fault::ShortRead(0));
    assert_eq!(
        store.get(b"key").unwrap_err().kind(),
        io::ErrorKind::UnexpectedEof
    );
    assert_eq!(store.direct_read_status().active, Some(0));
    let snapshot = store.snapshot(4, 64).unwrap();
    *fault.lock().unwrap() = Some(Fault::ShortRead(0));
    assert_eq!(
        snapshot.get(b"key").unwrap_err().kind(),
        io::ErrorKind::UnexpectedEof
    );
    assert_eq!(store.direct_read_status().active, Some(0));
    assert_eq!(store.get(b"key").unwrap().as_deref(), Some(&b"value"[..]));
}

#[test]
fn saturated_direct_reads_do_not_clear_an_uncertain_write() {
    use crate::store::fault_tests::{Fault, open_fault_store};
    let root = tempfile::tempdir().unwrap();
    let fault = Arc::new(Mutex::new(None));
    let mut store = open_fault_store(&root, Arc::clone(&fault)).unwrap();
    store.put(b"key", b"before").unwrap();
    *fault.lock().unwrap() = Some(Fault::SyncBefore);
    assert!(store.put(b"key", b"uncertain").is_err());
    store.enable_direct_read_limit(0).unwrap();
    assert_eq!(
        store.get(b"key").unwrap_err().kind(),
        io::ErrorKind::WouldBlock
    );
    store.set_active_direct_read_limit(1).unwrap();
    assert!(store.get(b"key").is_err());
    assert_eq!(store.direct_read_status().active, Some(0));
}

#[test]
fn direct_reads_use_log_published_with_index() {
    let dir = tempfile::tempdir().unwrap();
    let other_dir = tempfile::tempdir().unwrap();
    let mut store = Store::open(dir.path()).unwrap();
    let other = Store::open(other_dir.path()).unwrap();
    for (key, old, captured) in [
        (&b"a"[..], &b"old-a"[..], &b"new-a"[..]),
        (b"b", b"old-b", b"new-b"),
    ] {
        store.put(key, old).unwrap();
        other.put(key, captured).unwrap();
    }
    {
        let mut inner = store.inner.write().unwrap();
        let source = other.inner.read().unwrap();
        inner.log = Some(Arc::clone(&other.log));
        inner.index = Arc::clone(&source.index);
    }
    drop(other);
    store.enable_direct_read_limit(1).unwrap();
    assert_eq!(store.get(b"a").unwrap(), Some(b"new-a".to_vec()));
    assert_eq!(
        store.get_many(&[b"b", b"missing", b"a", b"b"]).unwrap(),
        vec![
            Some(b"new-b".to_vec()),
            None,
            Some(b"new-a".to_vec()),
            Some(b"new-b".to_vec())
        ]
    );
    assert_eq!(
        store.scan(None, None, 10).unwrap(),
        vec![
            (b"a".to_vec(), b"new-a".to_vec()),
            (b"b".to_vec(), b"new-b".to_vec())
        ]
    );
    store.set_active_direct_read_limit(0).unwrap();
    assert_eq!(
        store.get(b"a").unwrap_err().kind(),
        io::ErrorKind::WouldBlock
    );
    assert_eq!(
        store.get_many(&[b"a"]).unwrap_err().kind(),
        io::ErrorKind::WouldBlock
    );
    assert_eq!(
        store.scan(None, None, 1).unwrap_err().kind(),
        io::ErrorKind::WouldBlock
    );
}

#[test]
fn two_point_read_retains_captured_log_across_replacement() {
    let dir = tempfile::tempdir().unwrap();
    let other_dir = tempfile::tempdir().unwrap();
    let store = Store::open(dir.path()).unwrap();
    let other = Store::open(other_dir.path()).unwrap();
    for key in [&b"a"[..], &b"b"[..]] {
        store.put(key, b"old").unwrap();
        other.put(key, b"captured").unwrap();
    }
    {
        let mut inner = store.inner.write().unwrap();
        inner.log = Some(Arc::clone(&other.log));
        inner.index = Arc::clone(&other.inner.read().unwrap().index);
    }
    drop(other);
    store
        .read_two_consistent(b"a", b"b", |first, second| {
            assert_eq!(first, Some(b"captured".to_vec()));
            store.inner.write().unwrap().log = Some(Arc::clone(&store.log));
            assert_eq!(second()?, Some(b"captured".to_vec()));
            Ok(())
        })
        .unwrap();
}

#[test]
fn scan_and_bulk_read_ahead_detect_single_bit_corruption_and_handle_outliers() {
    let dir = tempfile::tempdir().unwrap();
    let store = Store::open(dir.path()).unwrap();
    let keys = (0_u32..400)
        .map(|i| format!("k-{i:04}").into_bytes())
        .collect::<Vec<_>>();
    let mut expected = Vec::new();
    for (i, key) in keys.iter().enumerate() {
        let value = if i == 150 {
            vec![0x77; crate::log::SCAN_READ_AHEAD_BYTES + 1024]
        } else if i == 200 {
            Vec::new()
        } else {
            format!("val-{i:04}-payload-padding-0123456789").into_bytes()
        };
        expected.push((key.clone(), value));
    }
    for chunk in expected.chunks(50) {
        let ops = chunk
            .iter()
            .map(|(k, v)| crate::BatchOperation::Put { key: k, value: v })
            .collect::<Vec<_>>();
        store.write_batch(&ops).unwrap();
    }
    // Create an out-of-order updated outlier at the tail of the log so a
    // sequential scan encounters a jump mid-window.
    expected[50].1 = b"updated-tail-outlier-payload-0123456789".to_vec();
    store.put(&expected[50].0, &expected[50].1).unwrap();

    // Verify Store::scan, Store::get_many, Transaction::scan and Snapshot::scan.
    assert_eq!(store.scan(None, None, 1024).unwrap(), expected);
    let key_refs = keys.iter().map(Vec::as_slice).collect::<Vec<_>>();
    let bulk = store.get_many(&key_refs).unwrap();
    assert_eq!(
        bulk,
        expected
            .iter()
            .map(|(_, v)| Some(v.clone()))
            .collect::<Vec<_>>()
    );
    let tx_rows = store
        .transaction_with_read_set(|tx| tx.scan(None, None, 1024))
        .unwrap();
    assert_eq!(tx_rows, expected);
    let snapshot = store.snapshot(1024, 64 * 1024).unwrap();
    assert_eq!(snapshot.scan(None, None, 1024).unwrap(), expected);

    // Flip a single bit in the first, middle, and last value of the coalesced
    // read-ahead window and verify every scan/bulk-read path fails closed.
    let log_file = OpenOptions::new()
        .read(true)
        .write(true)
        .open(dir.path().join("records.log"))
        .unwrap();
    for target_idx in [0_usize, 10, 120] {
        let loc = *store
            .inner
            .read()
            .unwrap()
            .index
            .get(keys[target_idx].as_slice())
            .unwrap();
        let mut original = [0_u8; 1];
        FileExt::read_exact_at(&log_file, &mut original, loc.offset).unwrap();
        log_file
            .write_all_at(&[original[0] ^ 0x01], loc.offset)
            .unwrap();

        assert_eq!(
            store.scan(None, None, 1024).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
        assert_eq!(
            store.get_many(&key_refs).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
        assert_eq!(
            store
                .transaction_with_read_set(|tx| tx.scan(None, None, 1024))
                .unwrap_err()
                .kind(),
            io::ErrorKind::InvalidData
        );
        assert_eq!(
            snapshot.scan(None, None, 1024).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );

        log_file.write_all_at(&original, loc.offset).unwrap();
    }
    assert_eq!(store.scan(None, None, 1024).unwrap(), expected);
}

#[test]
fn scan_read_ahead_does_not_fail_admitted_prefix_when_unadmitted_tail_is_truncated() {
    let dir = tempfile::tempdir().unwrap();
    let store = Store::open(dir.path()).unwrap();
    for i in 0_u32..20 {
        store
            .put(
                format!("k-{i:04}").as_bytes(),
                format!("value-{i:04}-0123456789abcdef").as_bytes(),
            )
            .unwrap();
    }
    let cutoff = store
        .inner
        .read()
        .unwrap()
        .index
        .get(b"k-0005".as_slice())
        .unwrap()
        .offset;
    let log_file = OpenOptions::new()
        .write(true)
        .open(dir.path().join("records.log"))
        .unwrap();
    // Truncate records starting at k-0005 while keeping k-0000..k-0004 intact.
    log_file.set_len(cutoff).unwrap();

    // Admitting only the first 4 entries must succeed even though k-0005.. are
    // within the 64 KiB peek window and now lie past EOF.
    let prefix = store
        .transaction(|tx| {
            let mut count = 0;
            tx.scan_admitted(None, None, 20, |_, _| {
                if count < 4 {
                    count += 1;
                    true
                } else {
                    false
                }
            })
        })
        .unwrap();
    assert_eq!(prefix.len(), 4);
    // Actually reading the truncated entry still fails.
    assert!(store.scan(None, None, 20).is_err());
}
