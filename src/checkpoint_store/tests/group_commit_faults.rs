//! Real log and witness I/O faults during a group of economy point writes.
use super::*;
use crate::{BatchOperation, MutationFailure};
use std::sync::atomic::AtomicUsize;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const GROUP: [&[u8]; 3] = [b"g0", b"g1", b"g2"];
const QUEUED: [&[u8]; 2] = [b"q0", b"q1"];

// A delta-mode store over the v2 fixture, whose witness is commit.state.
fn delta_fixture() -> (tempfile::TempDir, PathBuf) {
    let (dir, path, checkpoint, digest) = fixture();
    retry_lock(|| CheckpointStore::open(&path, &checkpoint, &digest))
        .unwrap()
        .rollover_managed(path.join("managed.emda-cp"))
        .unwrap();
    (dir, path)
}

fn open(path: &Path) -> CheckpointStore {
    let store = retry_lock(|| CheckpointStore::open_managed_with_deltas(path)).unwrap();
    store.set_delta_group_commit(true).unwrap();
    store
}

fn put(store: &CheckpointStore, key: &[u8]) -> Result<(), MutationFailure> {
    store.write_point_detailed_until(
        BatchOperation::Put { key, value: b"new" },
        Instant::now() + Duration::from_secs(30),
    )
}

struct Counting<T> {
    inner: T,
    appends: Arc<AtomicUsize>,
}

impl<T: LogIo> LogIo for Counting<T> {
    fn len(&self) -> io::Result<u64> {
        self.inner.len()
    }
    fn file_identity(&self) -> io::Result<Option<(u64, u64)>> {
        self.inner.file_identity()
    }
    fn read_exact_at(&self, bytes: &mut [u8], offset: u64) -> io::Result<()> {
        self.inner.read_exact_at(bytes, offset)
    }
    fn append_all(&self, bytes: &[u8]) -> io::Result<()> {
        self.appends.fetch_add(1, Ordering::SeqCst);
        self.inner.append_all(bytes)
    }
    fn sync_data(&self) -> io::Result<()> {
        self.inner.sync_data()
    }
}

fn wait_queued(store: &CheckpointStore, count: usize) {
    let deadline = Instant::now() + Duration::from_secs(10);
    while store.delta_capacity.group.lock().entries.len() < count {
        assert!(Instant::now() < deadline, "writers did not queue");
        std::thread::yield_now();
    }
}

struct Outcomes {
    group: Vec<std::thread::Result<Result<(), MutationFailure>>>,
    queued: Vec<Result<(), MutationFailure>>,
}

// Holds leadership so GROUP queues as one group, pauses its leader before
// the append until QUEUED is queued behind it, then lets the fault happen.
fn run_group(store: &CheckpointStore) -> Outcomes {
    let group = &store.delta_capacity.group;
    let (entered, wait) = std::sync::mpsc::channel();
    let (release, resume) = std::sync::mpsc::channel::<()>();
    let resume = Mutex::new(resume);
    *group.before_append.lock().unwrap() = Some(Box::new(move |records| {
        entered.send(records).unwrap();
        resume
            .lock()
            .unwrap()
            .recv_timeout(Duration::from_secs(10))
            .unwrap();
        Ok(())
    }));
    group.lock().leader = true;
    let outcomes = std::thread::scope(|scope| {
        let grouped: Vec<_> = GROUP
            .iter()
            .map(|key| {
                scope.spawn(move || {
                    std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| put(store, key)))
                })
            })
            .collect();
        wait_queued(store, GROUP.len());
        group.lock().leader = false;
        assert_eq!(wait.recv().unwrap(), GROUP.len(), "one group of three");
        let queued: Vec<_> = QUEUED
            .iter()
            .map(|key| scope.spawn(move || put(store, key)))
            .collect();
        wait_queued(store, QUEUED.len());
        release.send(()).unwrap();
        Outcomes {
            group: grouped.into_iter().map(|h| h.join().unwrap()).collect(),
            queued: queued.into_iter().map(|h| h.join().unwrap()).collect(),
        }
    });
    *group.before_append.lock().unwrap() = None;
    outcomes
}

fn check_outcomes(store: &CheckpointStore, path: &Path, outcomes: &Outcomes) {
    // No acknowledgement: every grouped record has an unknown outcome (or
    // its writer saw the leader's panic), never success.
    for outcome in &outcomes.group {
        match outcome {
            Ok(Err(MutationFailure::OutcomeUnknown(_))) | Err(_) => {}
            other => panic!("grouped write: {other:?}"),
        }
    }
    assert!(
        outcomes
            .group
            .iter()
            .any(|o| matches!(o, Ok(Err(MutationFailure::OutcomeUnknown(_))))),
        "at least the waiting writers learn the outcome is unknown"
    );
    // Queued behind the failed group, never appended: a certain refusal.
    for outcome in &outcomes.queued {
        assert!(
            matches!(outcome, Err(MutationFailure::Rejected(_))),
            "{outcome:?}"
        );
    }
    let status = store.delta_group_commit_status();
    // A leader that panicked inside the append counts nothing; the others
    // count the failed group.
    let panicked = outcomes.group.iter().any(|o| o.is_err());
    assert_eq!(status.failed_groups, u64::from(!panicked), "{status:?}");
    assert_eq!(store.direct_write_status().active, 0);
    {
        let queue = store.delta_capacity.group.lock();
        assert!(queue.entries.is_empty() && !queue.leader);
        assert_eq!((queue.records, queue.bytes), (0, 0));
    }
    failed_instance_rejects_all_operations(store, path);
}

// Reopen: the acknowledged writes are intact, queued ones are absent and a
// grouped one is present only as the whole record it wrote.
fn check_reopen(path: &Path, label: &str) -> &'static str {
    match retry_lock(|| CheckpointStore::open_managed_with_deltas(path)) {
        Ok(reopened) => {
            assert_eq!(
                reopened.get(b"base").unwrap().as_deref(),
                Some(&b"acknowledged"[..]),
                "{label}"
            );
            assert_eq!(
                reopened.get(b"acked").unwrap().as_deref(),
                Some(&b"v"[..]),
                "{label}"
            );
            for key in QUEUED {
                assert_eq!(reopened.get(key).unwrap(), None, "{label}");
            }
            for key in GROUP {
                let value = reopened.get(key).unwrap();
                assert!(value.is_none() || value.as_deref() == Some(&b"new"[..]));
            }
            "reopened"
        }
        Err(error) => {
            assert!(
                matches!(
                    error.kind(),
                    io::ErrorKind::InvalidData | io::ErrorKind::UnexpectedEof
                ),
                "{label}: {error}"
            );
            "torn tail refused"
        }
    }
}

fn group_length() -> usize {
    GROUP
        .iter()
        .map(|key| record::encode(Operation::Put, key, b"new").unwrap().len())
        .sum()
}

#[test]
fn group_log_faults_never_acknowledge_retry_or_lose_acknowledged_writes() {
    let length = group_length();
    let first = length / GROUP.len();
    let faults = [0, 1, first - 1, first, first + 1, length - 1, length]
        .map(LogFault::Partial)
        .into_iter()
        .chain([
            LogFault::Panic(3),
            LogFault::Panic(length),
            LogFault::SyncBefore,
            LogFault::SyncAfter,
            LogFault::SyncTimeout,
            LogFault::SyncWouldBlock,
        ]);
    let mut summary = Vec::new();
    for fault in faults {
        let (_dir, path) = delta_fixture();
        let mut store = open(&path);
        put(&store, b"acked").unwrap_or_else(|e| panic!("{e:?}"));
        store.put(b"acked", b"v").unwrap();
        let file = OpenOptions::new()
            .read(true)
            .append(true)
            .open(path.join("records.log"))
            .unwrap();
        let appends = Arc::new(AtomicUsize::new(0));
        store.log.replace_io_for_test(Box::new(Counting {
            inner: FaultLog { file, fault },
            appends: Arc::clone(&appends),
        }));
        let outcomes = run_group(&store);
        let label = format!("{:?}", std::mem::discriminant(&fault));
        check_outcomes(&store, &path, &outcomes);
        assert_eq!(appends.load(Ordering::SeqCst), 1, "never retried: {label}");
        drop(store);
        summary.push(check_reopen(&path, &label));
    }
    eprintln!("group log faults: {summary:?}");
}

#[test]
fn group_witness_faults_never_acknowledge_retry_or_lose_acknowledged_writes() {
    let faults = [0, 1, witness::WITNESS_SIZE / 2, witness::WITNESS_SIZE]
        .map(WitnessFault::Partial)
        .into_iter()
        .chain([
            WitnessFault::Panic(3),
            WitnessFault::Panic(witness::WITNESS_SIZE),
            WitnessFault::SyncBefore,
            WitnessFault::SyncAfter,
        ]);
    let mut summary = Vec::new();
    for fault in faults {
        let (_dir, path) = delta_fixture();
        let mut store = open(&path);
        store.put(b"acked", b"v").unwrap();
        let log = fs::read(path.join("records.log")).unwrap();
        let id =
            witness::parse_header(log[..witness::LOG_HEADER_SIZE].try_into().unwrap()).unwrap();
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .open(path.join("commit.state"))
            .unwrap();
        store.log.attach_test_witness(Witness::for_test(
            Box::new(FaultWitness { file, fault }),
            id,
            log.len() as u64,
        ));
        let appends = Arc::new(AtomicUsize::new(0));
        let file = OpenOptions::new()
            .read(true)
            .append(true)
            .open(path.join("records.log"))
            .unwrap();
        store.log.replace_io_for_test(Box::new(Counting {
            inner: file,
            appends: Arc::clone(&appends),
        }));
        let outcomes = run_group(&store);
        check_outcomes(&store, &path, &outcomes);
        assert_eq!(appends.load(Ordering::SeqCst), 1, "never retried");
        drop(store);
        summary.push(check_reopen(&path, "witness"));
    }
    eprintln!("group witness faults: {summary:?}");
}
