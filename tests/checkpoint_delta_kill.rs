//! Managed delta recovery after process interruption and at fixed witness
//! boundaries. Recovery must preserve all ACKs and at most one full pending
//! batch. A torn append requires explicit repair on the test fixture.
use database_engine::{BatchOperation, CheckpointStore, Store};
use std::collections::BTreeMap;
use std::fs;
use std::io::{BufRead, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::Duration;

const BATCH: u64 = 50;

fn key(n: u64) -> Vec<u8> {
    format!("key-{:010}", n.wrapping_mul(2_654_435_761) % 10_000_000_000).into_bytes()
}

fn value(n: u64) -> Vec<u8> {
    n.to_le_bytes().to_vec()
}

fn write_batch(n: u64, write: impl FnOnce(&[BatchOperation<'_>])) {
    let keys: Vec<_> = (n..n + BATCH).map(key).collect();
    let values: Vec<_> = (n..n + BATCH).map(value).collect();
    let ops: Vec<_> = keys
        .iter()
        .zip(&values)
        .map(|(key, value)| BatchOperation::Put { key, value })
        .collect();
    write(&ops);
}

// Every operation uses a fixed-width key and value. A fresh store gives
// the exact bytes of the next DB02 batch without duplicating its codec.
fn encoded_batch(n: u64) -> Vec<u8> {
    let dir = tempfile::tempdir().unwrap();
    let store = Store::open(dir.path()).unwrap();
    let log = dir.path().join("records.log");
    let start = log.metadata().unwrap().len() as usize;
    write_batch(n, |ops| store.write_batch(ops).unwrap());
    std::fs::read(log).unwrap().split_off(start)
}

fn recover(path: &Path, header: u64, acknowledged: u64) -> CheckpointStore {
    let err = match CheckpointStore::open_managed_with_deltas(path) {
        Ok(store) => return store,
        Err(err) => err,
    };
    let next = encoded_batch(acknowledged);
    let boundary = header + (acknowledged / BATCH) * next.len() as u64;
    assert_eq!(err.kind(), std::io::ErrorKind::InvalidData);
    assert_eq!(
        err.to_string(),
        format!("incomplete log record at byte {boundary}; store was not modified")
    );
    let log = path.join("records.log");
    let before = std::fs::read(&log).unwrap();
    let (prefix, tail) = before.split_at(boundary as usize);
    assert!(!tail.is_empty() && tail.len() < next.len() && next.starts_with(tail));
    // Only the engine's explicit, witness-checked repair may remove it.
    assert_eq!(
        Store::discard_incomplete_tail(path).unwrap(),
        Some(tail.len() as u64)
    );
    assert_eq!(std::fs::read(&log).unwrap(), prefix);
    eprintln!("repaired {} bytes of an unacknowledged batch", tail.len());
    CheckpointStore::open_managed_with_deltas(path).unwrap()
}

fn child(path: &Path, start: u64) {
    let store = CheckpointStore::open_managed_with_deltas(path).unwrap();
    // A kill during maintenance can leave the chain full. A server's worker
    // is woken by the first refused writer; this child has no worker, so it
    // finishes pending maintenance before writing.
    maintain(&store);
    let mut out = std::io::stdout().lock();
    let mut n = start;
    loop {
        write_batch(n, |ops| store.write_batch(ops).unwrap());
        n += BATCH;
        // Acknowledged: everything below `n` is durable.
        writeln!(out, "{n}").unwrap();
        out.flush().unwrap();
        // Runs are published when the overlay fills; maintenance follows
        // the selection policy until no merge is eligible.
        // Small runs every 1,000 keys used to fill the 10-run chain near
        // 77k keys; maintenance now merges and folds runs into the base.
        if n % 1_000 == 0 {
            store.publish_delta().unwrap();
            maintain(&store);
        }
    }
}

fn maintain(store: &CheckpointStore) {
    loop {
        match store.run_delta_maintenance().unwrap() {
            database_engine::MaintenanceOutcome::Idle => break,
            database_engine::MaintenanceOutcome::Stale => panic!("no concurrent change"),
            _ => {}
        }
    }
}

#[test]
fn killed_writers_keep_every_acknowledged_write() {
    if let Ok(dir) = std::env::var("EMDA_DELTA_KILL_CHILD") {
        let start = std::env::var("EMDA_DELTA_KILL_START")
            .unwrap()
            .parse()
            .unwrap();
        child(Path::new(&dir), start);
        return;
    }
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("store");
    {
        let store = Store::open(&path).unwrap();
        let digest = store.checkpoint_to(root.path().join("initial")).unwrap();
        drop(store);
        let checkpoint =
            CheckpointStore::open(&path, root.path().join("initial"), &digest).unwrap();
        checkpoint
            .rollover_managed(root.path().join("managed"))
            .unwrap();
    }
    let header = path.join("records.log").metadata().unwrap().len();
    let exe = std::env::current_exe().unwrap();
    let mut acknowledged = 0_u64;
    let mut seed = 0x9e37_79b9_u64;
    // Past 4 x 16,384 + 16,384 distinct keys, where merging within the
    // overlay bound used to stall the writer.
    let target = 120_000_u64;
    let max_rounds = 80;
    let mut round = 0;
    while acknowledged < target {
        assert!(round < max_rounds, "no progress past {acknowledged} keys");
        let mut child = Command::new(&exe)
            .args([
                "--exact",
                "killed_writers_keep_every_acknowledged_write",
                "--nocapture",
            ])
            .env("EMDA_DELTA_KILL_CHILD", &path)
            .env("EMDA_DELTA_KILL_START", acknowledged.to_string())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        // Start the random timer at the first ACK on fast hosts and for
        // at least the first 20 cuts everywhere. If debug builds fall behind,
        // wait for enough additional ACKs to leave at most 2,000 keys per
        // remaining round. Never count startup or pending maintenance time.
        let floor = target.saturating_sub((max_rounds - round - 1) * 2_000);
        let mut output = std::io::BufReader::new(child.stdout.take().unwrap());
        let mut line = String::new();
        loop {
            line.clear();
            if output.read_line(&mut line).unwrap() == 0 {
                let mut stderr = String::new();
                let _ =
                    std::io::Read::read_to_string(&mut child.stderr.take().unwrap(), &mut stderr);
                panic!("round {round}: the child exited before acknowledging: {stderr}");
            }
            if let Ok(n) = line.trim().parse::<u64>() {
                assert_eq!(n, acknowledged + BATCH, "round {round}: ACK gap");
                acknowledged = n;
                if acknowledged >= floor {
                    break;
                }
            }
        }
        std::thread::sleep(Duration::from_millis(150 + seed % 900));
        child.kill().unwrap();
        let status = child.wait().unwrap();
        #[cfg(unix)]
        assert_eq!(
            std::os::unix::process::ExitStatusExt::signal(&status),
            Some(9)
        );
        assert!(!status.success(), "unexpected clean shutdown");
        for line in output.lines() {
            if let Ok(n) = line.unwrap().trim().parse::<u64>() {
                acknowledged = acknowledged.max(n);
            }
        }
        // Reopen: every acknowledged key is present with its value, and the
        // only other keys are from the one batch that may have been in flight.
        let opened = std::time::Instant::now();
        let store = recover(&path, header, acknowledged);
        // Measured before the per-key checks below, which are not open cost.
        let open_time = opened.elapsed();
        // One ordered scan holds the whole store: every acknowledged key with
        // its value, plus at most the one batch that was in flight, and no
        // other key at all.
        let mut stored = std::collections::HashMap::new();
        let mut after: Option<Vec<u8>> = None;
        loop {
            let page = store.scan(after.as_deref(), None, 1024).unwrap();
            let Some(last) = page.last() else { break };
            after = Some(last.0.clone());
            stored.extend(page);
        }
        for n in 0..acknowledged {
            assert_eq!(
                stored.get(&key(n)),
                Some(&value(n)),
                "round {round} key {n}"
            );
        }
        let mut present = acknowledged;
        while stored.contains_key(&key(present)) {
            present += 1;
        }
        assert!(present - acknowledged <= BATCH, "round {round}");
        assert_eq!(
            stored.len() as u64,
            present,
            "round {round}: unexpected keys"
        );
        // Point reads agree with the scan at the boundary.
        for n in acknowledged.saturating_sub(BATCH)..present + 2 * BATCH {
            assert_eq!(
                store.get(&key(n)).unwrap(),
                (n < present).then(|| value(n)),
                "round {round} key {n}"
            );
        }
        // A batch is atomic: all of the in-flight one or none of it.
        assert!(
            present == acknowledged || present == acknowledged + BATCH,
            "round {round}"
        );
        acknowledged = present;
        eprintln!(
            "round {round}: {acknowledged} keys, {} runs, open {:?} {:?}, dir entries {}, log {} bytes",
            store.delta_runs().unwrap(),
            open_time,
            store.delta_open_timings().unwrap(),
            std::fs::read_dir(&path).unwrap().count(),
            std::fs::metadata(path.join("records.log")).unwrap().len()
        );
        round += 1;
    }
    // Interrupted publications, merges and opens leave unselected runs and
    // stages. Cleanup removes them; the store still holds every key.
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let listed = store.delta_orphans().unwrap();
    let removed = store.cleanup_delta_orphans().unwrap();
    assert_eq!(listed.runs, removed.runs);
    assert!(listed.skipped.is_empty());
    assert!(removed.runs.iter().all(|run| !run.exists()));
    let again = store.cleanup_delta_orphans().unwrap();
    assert!(again.runs.is_empty(), "{again:?}");
    eprintln!(
        "cleanup removed {} runs and {} stages",
        removed.runs.len(),
        removed.stages.len()
    );
    drop(store);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    for n in 0..acknowledged {
        assert_eq!(store.get(&key(n)).unwrap(), Some(value(n)));
    }
}

fn copy_dir(from: &Path, to: &Path) {
    let mut copy = Command::new("cp");
    // A Linux V3 log carries the commit boundary in an extended attribute.
    // Plain recursive copies drop it and leave every trial unable to open.
    #[cfg(target_os = "linux")]
    copy.arg("--preserve=xattr");
    let status = copy.arg("-R").arg(from).arg(to).status().unwrap();
    assert!(status.success());
}

fn timed_open(path: &Path) -> Vec<(&'static str, Duration)> {
    let store = CheckpointStore::open_managed_with_deltas(path).unwrap();
    store.delta_open_timings().unwrap()
}

/// Paired reopen diagnosis on one kill-grown store: each variant changes one
/// variable, and every measurement opens a fresh copy once.
#[test]
#[ignore = "diagnostic; run with --ignored --nocapture"]
fn paired_reopen_after_kills() {
    let root = tempfile::tempdir().unwrap();
    let grown = root.path().join("grown");
    let path = grown.join("store");
    {
        let store = Store::open(&path).unwrap();
        let digest = store.checkpoint_to(grown.join("initial")).unwrap();
        drop(store);
        CheckpointStore::open(&path, grown.join("initial"), &digest)
            .unwrap()
            .rollover_managed(grown.join("managed"))
            .unwrap();
    }
    let exe = std::env::current_exe().unwrap();
    let mut acknowledged = 0_u64;
    let mut seed = 0x1234_5678_u64;
    while acknowledged < 82_000 {
        let mut child = Command::new(&exe)
            .args([
                "--exact",
                "killed_writers_keep_every_acknowledged_write",
                "--nocapture",
            ])
            .env("EMDA_DELTA_KILL_CHILD", &path)
            .env("EMDA_DELTA_KILL_START", acknowledged.to_string())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        std::thread::sleep(Duration::from_millis(1_500 + seed % 1_000));
        child.kill().unwrap();
        child.wait().unwrap();
        for line in std::io::BufReader::new(child.stdout.take().unwrap()).lines() {
            if let Ok(n) = line.unwrap().trim().parse::<u64>() {
                acknowledged = acknowledged.max(n);
            }
        }
    }
    // The manifest records absolute paths, so variants are measured by
    // swapping copies into the same location.
    let original = root.path().join("original");
    copy_dir(&grown, &original);
    let variant = |name: &str, prepare: &dyn Fn(&Path)| {
        for repeat in 0..3 {
            std::fs::remove_dir_all(&grown).unwrap();
            copy_dir(&original, &grown);
            prepare(&path);
            let timings = timed_open(&path);
            eprintln!("{name} #{repeat}: {timings:?}");
        }
    };
    let adopt = |path: &Path| drop(CheckpointStore::open_managed_with_deltas(path).unwrap());
    let adopt_and_clean = |path: &Path| {
        let store = CheckpointStore::open_managed_with_deltas(path).unwrap();
        eprintln!(
            "cleanup: {:?}",
            store.cleanup_delta_orphans().unwrap().runs.len()
        );
    };
    eprintln!(
        "store: {acknowledged} keys, dir entries {}",
        std::fs::read_dir(&path).unwrap().count()
    );
    variant("as left (adoption may be pending, orphans kept)", &|_| {});
    variant("adopted, orphans kept", &adopt);
    variant("adopted, orphans removed", &adopt_and_clean);
}

#[test]
fn torn_batch_after_published_delta_requires_explicit_repair() {
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("store");
    let base = root.path().join("initial");
    let initial = Store::open(&path).unwrap();
    let digest = initial.checkpoint_to(&base).unwrap();
    drop(initial);
    CheckpointStore::open(&path, base, &digest)
        .unwrap()
        .rollover_managed(root.path().join("managed"))
        .unwrap();
    let log = path.join("records.log");
    let header = log.metadata().unwrap().len();
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    write_batch(0, |ops| store.write_batch(ops).unwrap());
    store.publish_delta().unwrap();
    drop(store);
    let next = encoded_batch(BATCH);
    for cut in [1, next.len() / 2, next.len() - 1] {
        let mut file = std::fs::OpenOptions::new().append(true).open(&log).unwrap();
        file.write_all(&next[..cut]).unwrap();
        file.sync_all().unwrap();
        drop(file);
        assert!(CheckpointStore::open_managed_with_deltas(&path).is_err());
        let reopened = recover(&path, header, BATCH);
        for n in 0..2 * BATCH {
            assert_eq!(
                reopened.get(&key(n)).unwrap(),
                (n < BATCH).then(|| value(n))
            );
        }
    }
}

#[derive(Clone, Copy, Debug)]
enum LogFormat {
    V2,
    #[cfg(target_os = "linux")]
    V3,
}

const RECOVERY_FORMATS: &[LogFormat] = &[
    LogFormat::V2,
    #[cfg(target_os = "linux")]
    LogFormat::V3,
];

#[cfg(target_os = "linux")]
const WITNESS_XATTR: &str = "user.db.commit.v3";

impl LogFormat {
    fn witness(self, path: &Path) -> Vec<u8> {
        match self {
            Self::V2 => fs::read(path.join("commit.state")).unwrap(),
            #[cfg(target_os = "linux")]
            Self::V3 => {
                let file = fs::File::open(path.join("records.log")).unwrap();
                let mut bytes = [0; 36];
                assert_eq!(
                    rustix::fs::fgetxattr(&file, WITNESS_XATTR, &mut bytes).unwrap(),
                    bytes.len()
                );
                bytes.to_vec()
            }
        }
    }

    fn restore_witness(self, path: &Path, bytes: &[u8]) {
        match self {
            Self::V2 => fs::write(path.join("commit.state"), bytes).unwrap(),
            #[cfg(target_os = "linux")]
            Self::V3 => {
                let file = fs::File::open(path.join("records.log")).unwrap();
                rustix::fs::fsetxattr(&file, WITNESS_XATTR, bytes, rustix::fs::XattrFlags::REPLACE)
                    .unwrap();
            }
        }
    }
}

struct DeltaRecoveryFixture {
    root: tempfile::TempDir,
    path: PathBuf,
    before_run: Vec<u8>,
    after_overlay: Vec<u8>,
    after_batch: Vec<u8>,
}

fn delta_recovery_fixture(format: LogFormat) -> DeltaRecoveryFixture {
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("store");
    let base = root.path().join("initial");
    fs::create_dir(&path).unwrap();
    let magic = match format {
        LogFormat::V2 => {
            fs::write(
                path.join("records.log"),
                include_bytes!("fixtures/v2-empty-records.log"),
            )
            .unwrap();
            fs::write(
                path.join("commit.state"),
                include_bytes!("fixtures/v2-empty-commit.state"),
            )
            .unwrap();
            b"EMDALOG2"
        }
        #[cfg(target_os = "linux")]
        LogFormat::V3 => b"EMDALOG3",
    };
    let store = Store::open(&path).unwrap();
    assert!(
        fs::read(path.join("records.log"))
            .unwrap()
            .starts_with(magic)
    );
    store.put(b"base", b"selected").unwrap();
    let digest = store.checkpoint_to(&base).unwrap();
    drop(store);
    CheckpointStore::open(&path, base, &digest)
        .unwrap()
        .rollover_managed(root.path().join("managed"))
        .unwrap();

    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let before_run = format.witness(&path);
    write_batch(0, |ops| store.write_batch(ops).unwrap());
    store.publish_delta().unwrap();
    assert_eq!(store.delta_runs().unwrap(), 1);
    store.put(b"overlay", b"witnessed").unwrap();
    let after_overlay = format.witness(&path);
    write_batch(BATCH, |ops| store.write_batch(ops).unwrap());
    drop(store);
    let after_batch = format.witness(&path);
    assert_ne!(before_run, after_overlay);
    assert_ne!(after_overlay, after_batch);
    DeltaRecoveryFixture {
        root,
        path,
        before_run,
        after_overlay,
        after_batch,
    }
}

#[test]
fn complete_batch_after_selected_delta_is_adopted_through_eof() {
    let mut expected = BTreeMap::from([
        (b"base".to_vec(), b"selected".to_vec()),
        (b"overlay".to_vec(), b"witnessed".to_vec()),
    ]);
    expected.extend((0..2 * BATCH).map(|n| (key(n), value(n))));
    let expected: Vec<_> = expected.into_iter().collect();

    for &format in RECOVERY_FORMATS {
        let fixture = delta_recovery_fixture(format);
        let path = &fixture.path;
        // The batch bytes remain complete while the witness lags at the overlay.
        format.restore_witness(path, &fixture.after_overlay);
        let mut files = file_contents(fixture.root.path());
        // Only the V2 witness file changes. V3 adoption updates the log xattr.
        if matches!(format, LogFormat::V2) {
            files.insert(path.join("commit.state"), fixture.after_batch.clone());
        }

        // Check both the adopting open and a fresh open of the adopted store.
        for _ in 0..2 {
            let store = CheckpointStore::open_managed_with_deltas(path).unwrap();
            assert_eq!(format.witness(path), fixture.after_batch, "{format:?}");
            assert_eq!(store.delta_runs().unwrap(), 1, "{format:?}");
            assert_eq!(
                store.scan(None, None, 1024).unwrap(),
                expected,
                "{format:?}"
            );
            assert_eq!(file_contents(fixture.root.path()), files, "{format:?}");
        }
    }
}

fn file_contents(root: &Path) -> BTreeMap<PathBuf, Vec<u8>> {
    let mut files = BTreeMap::new();
    for entry in fs::read_dir(root).unwrap() {
        let entry = entry.unwrap();
        let path = entry.path();
        if entry.file_type().unwrap().is_dir() {
            files.extend(file_contents(&path));
        } else {
            let bytes = fs::read(&path).unwrap();
            files.insert(path, bytes);
        }
    }
    files
}

#[test]
fn selected_delta_beyond_witness_is_rejected_without_changes() {
    for &format in RECOVERY_FORMATS {
        let fixture = delta_recovery_fixture(format);
        let path = &fixture.path;
        // Use a valid earlier witness from this same log, before the run.
        format.restore_witness(path, &fixture.before_run);
        let files = file_contents(fixture.root.path());
        let error = CheckpointStore::open_managed_with_deltas(path)
            .err()
            .expect("selected delta extends beyond the witness");
        assert_eq!(error.kind(), std::io::ErrorKind::InvalidData, "{format:?}");
        assert_eq!(format.witness(path), fixture.before_run, "{format:?}");
        assert_eq!(file_contents(fixture.root.path()), files, "{format:?}");
    }
}
