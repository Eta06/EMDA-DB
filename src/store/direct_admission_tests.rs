//! Direct-write admission includes writers waiting at the ordinary barrier.
use super::*;
use std::sync::{Arc, mpsc};
use std::thread;
use std::time::{Duration, Instant};

#[test]
fn direct_limit_covers_writer_barrier_wait_and_releases_after_recovery() {
    let root = tempfile::tempdir().unwrap();
    let store = Arc::new(Store::open(root.path()).unwrap());
    store.set_active_direct_write_limit(1).unwrap();
    let held = store.writes.write().unwrap();
    let writing = Arc::clone(&store);
    let worker = thread::spawn(move || writing.put(b"first", b"committed"));
    let timeout = Instant::now() + Duration::from_secs(10);
    while store.direct_write_status().active != 1 {
        assert!(Instant::now() < timeout);
        thread::yield_now();
    }
    assert_eq!(
        store.set_active_direct_write_limit(0).unwrap_err().kind(),
        io::ErrorKind::WouldBlock
    );
    let second_store = Arc::clone(&store);
    let (done_tx, done_rx) = mpsc::channel();
    let second = thread::spawn(move || {
        done_tx
            .send(second_store.put(b"second", b"rejected"))
            .unwrap();
    });
    let early = done_rx.recv_timeout(Duration::from_secs(5));
    drop(held);
    worker.join().unwrap().unwrap();
    second.join().unwrap();
    assert_eq!(
        early
            .expect("over-limit write blocked instead of rejecting")
            .unwrap_err()
            .kind(),
        io::ErrorKind::WouldBlock
    );
    assert_eq!(store.direct_write_status().active, 0);
    assert_eq!(store.get(b"second").unwrap(), None);
    drop(store);
    let recovered = crate::test_support::retry_lock(|| Store::open(root.path())).unwrap();
    assert_eq!(
        recovered.get(b"first").unwrap().as_deref(),
        Some(&b"committed"[..])
    );
    assert_eq!(recovered.get(b"second").unwrap(), None);
}

#[test]
fn timed_point_write_releases_capacity_and_preserves_mixed_record_recovery() {
    use crate::{BatchOperation, MutationFailure};
    use std::io::ErrorKind;

    let root = tempfile::tempdir().unwrap();
    let store = Store::open_with_limits(root.path(), Some(4096), Some(2)).unwrap();
    store
        .write_batch(&[BatchOperation::Put {
            key: b"batch",
            value: b"prior",
        }])
        .unwrap();
    store.set_group_commit_limits(4096, 1).unwrap();
    let occupied = store.commits.reserve_for_test(1).unwrap();
    let candidate = BatchOperation::Put {
        key: b"point",
        value: b"next",
    };
    let before = store.log.len().unwrap();
    thread::scope(|scope| {
        let (send, receive) = mpsc::channel();
        let store = &store;
        scope.spawn(move || {
            let result = store
                .write_point_detailed_until(candidate, Instant::now() + Duration::from_millis(40));
            send.send(result).unwrap();
        });
        let result = receive.recv_timeout(Duration::from_secs(5));
        drop(occupied);
        assert!(matches!(
            result.expect("expired point write retained its reservation"),
            Err(MutationFailure::Rejected(error)) if error.kind() == ErrorKind::TimedOut
        ));
    });
    assert_eq!(store.log.len().unwrap(), before);
    assert_eq!(store.get(b"point").unwrap(), None);
    let deadline = Instant::now() + Duration::from_secs(5);
    store
        .write_point_detailed_until(candidate, deadline)
        .unwrap();
    let third = BatchOperation::Put {
        key: b"extra",
        value: b"over quota",
    };
    assert!(matches!(
        store.write_point_detailed_until(third, deadline),
        Err(MutationFailure::Rejected(_))
    ));
    store
        .write_point_detailed_until(BatchOperation::Delete { key: b"batch" }, deadline)
        .unwrap();
    drop(store);
    let reopened = crate::test_support::retry_lock(|| {
        Store::open_with_limits(root.path(), Some(4096), Some(2))
    })
    .unwrap();
    assert_eq!(
        reopened.get(b"point").unwrap().as_deref(),
        Some(&b"next"[..])
    );
    assert_eq!(reopened.get(b"batch").unwrap(), None);
    assert_eq!(reopened.get(b"extra").unwrap(), None);
}
