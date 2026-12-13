//! Matched durable key-value writes, with verified reopen.
use database_engine::{BatchOperation, CheckpointStore, DeltaMaintenanceWorker, Store};
use rusqlite::{Connection, params};
use serde_json::json;
use std::ops::Range;
use std::path::Path;
use std::sync::Arc;
use std::sync::Barrier;
use std::thread;
use std::time::{Duration, Instant};

type Entry = ([u8; 8], [u8; 64]);
type Timing = (u128, Vec<ClientTiming>);
const MAX_SCALE_KEYS: usize = 40_000_000;

enum Fixture {
    Prepared(Vec<Entry>),
    Streamed(Range<usize>),
}

impl Fixture {
    fn len(&self) -> usize {
        match self {
            Self::Prepared(rows) => rows.len(),
            Self::Streamed(range) => range.len(),
        }
    }
}

struct ClientTiming {
    writes: Vec<u128>,
    reads: Vec<u128>,
}

struct VerifiedRun {
    group_counts: Option<(u64, u64)>,
    timing: Timing,
    pre_reopen_peak_rss_kib: Option<u64>,
    reopen_ns: u128,
    verify_ns: u128,
}

fn peak_rss_kib() -> Option<u64> {
    #[cfg(target_os = "linux")]
    {
        let status = std::fs::read_to_string("/proc/self/status").ok()?;
        status.lines().find_map(|line| {
            line.strip_prefix("VmHWM:")?
                .split_whitespace()
                .next()?
                .parse()
                .ok()
        })
    }
    #[cfg(not(target_os = "linux"))]
    None
}

fn entry(index: usize) -> Entry {
    let key = (index as u64).to_be_bytes();
    let mut value = [b'x'; 64];
    value[..8].copy_from_slice(&key);
    (key, value)
}

fn sample(
    clients: usize,
    requests: usize,
    batch: usize,
    streamed: bool,
    write: impl Fn(usize, &Barrier, &Barrier, Fixture) -> ClientTiming + Sync,
) -> Timing {
    let ready = Barrier::new(clients + 1);
    let start = Barrier::new(clients + 1);
    thread::scope(|scope| {
        let handles: Vec<_> = (0..clients)
            .map(|client| {
                let per_client = requests * batch;
                let (ready, start, write) = (&ready, &start, &write);
                scope.spawn(move || {
                    let begin = client * per_client;
                    let range = begin..begin + per_client;
                    let fixture = if streamed {
                        Fixture::Streamed(range)
                    } else {
                        Fixture::Prepared(range.map(entry).collect())
                    };
                    write(batch, ready, start, fixture)
                })
            })
            .collect();
        ready.wait();
        let begin = Instant::now();
        start.wait();
        let samples = handles
            .into_iter()
            .map(|handle| handle.join().unwrap())
            .collect();
        (begin.elapsed().as_nanos(), samples)
    })
}

fn measure(
    ready: &Barrier,
    start: &Barrier,
    entries: Fixture,
    batch: usize,
    mut write: impl FnMut(&[Entry]),
    mut read: Option<impl FnMut(&Entry)>,
) -> ClientTiming {
    let mut writes = Vec::with_capacity(entries.len() / batch);
    let mut reads = Vec::with_capacity(if read.is_some() { entries.len() } else { 0 });
    ready.wait();
    start.wait();
    let mut sample_request = |request: &[Entry]| {
        let begin = Instant::now();
        write(request);
        writes.push(begin.elapsed().as_nanos());
        if let Some(read) = &mut read {
            let begin = Instant::now();
            read(&request[0]);
            reads.push(begin.elapsed().as_nanos());
        }
    };
    match entries {
        Fixture::Prepared(rows) => {
            for request in rows.chunks_exact(batch) {
                sample_request(request);
            }
        }
        Fixture::Streamed(range) => {
            let mut request = Vec::with_capacity(batch);
            for start in range.step_by(batch) {
                request.clear();
                request.extend((start..start + batch).map(entry));
                sample_request(&request);
            }
        }
    }
    ClientTiming { writes, reads }
}

enum Writer {
    Ordinary(Box<Store>),
    Economy {
        // Stop maintenance before reopening the store for verification.
        _worker: DeltaMaintenanceWorker,
        point: bool,
        store: Arc<CheckpointStore>,
    },
}

impl Writer {
    fn economy(path: &Path, point: bool) -> std::io::Result<Self> {
        let store = Arc::new(CheckpointStore::open_managed_with_deltas(path)?);
        store.set_delta_quota(Some(4 << 30))?;
        store.set_delta_group_commit(true)?;
        store.set_delta_reclaim_reserve(true)?;
        store.set_delta_reclaim_reserve_options(true, true)?;
        let worker = CheckpointStore::start_delta_maintenance_worker(&store)?;
        Ok(Self::Economy {
            _worker: worker,
            point,
            store,
        })
    }
}

fn emda(
    path: &Path,
    clients: usize,
    requests: usize,
    batch: usize,
    mixed: bool,
    streamed: bool,
    open: impl Fn(&Path) -> std::io::Result<Writer>,
) -> VerifiedRun {
    let store = open(path).unwrap();
    let result = sample(
        clients,
        requests,
        batch,
        streamed,
        |batch, ready, start, entries| {
            measure(
                ready,
                start,
                entries,
                batch,
                |request| {
                    if let [(key, value)] = request {
                        match &store {
                            Writer::Ordinary(s) => s.put(key, value).unwrap(),
                            Writer::Economy {
                                store, point: true, ..
                            } => {
                                store
                                    .write_point_detailed_until(
                                        BatchOperation::Put { key, value },
                                        Instant::now() + Duration::from_secs(15),
                                    )
                                    .unwrap();
                            }
                            Writer::Economy { store, .. } => store.put(key, value).unwrap(),
                        }
                    } else {
                        let writes: Vec<_> = request
                            .iter()
                            .map(|(key, value)| BatchOperation::Put { key, value })
                            .collect();
                        match &store {
                            Writer::Ordinary(s) => s.write_batch(&writes),
                            Writer::Economy { store, .. } => store.write_batch(&writes),
                        }
                        .unwrap();
                    }
                },
                mixed.then_some(|(key, value): &Entry| {
                    let actual = match &store {
                        Writer::Ordinary(s) => s.get(key),
                        Writer::Economy { store, .. } => store.get(key),
                    }
                    .unwrap();
                    assert_eq!(actual.as_deref(), Some(value.as_slice()));
                }),
            )
        },
    );
    let pre_reopen_peak_rss_kib = peak_rss_kib();
    let group_counts = match &store {
        Writer::Economy {
            store, point: true, ..
        } => {
            let status = store.delta_group_commit_status();
            assert_eq!(
                status.grouped_records + status.single_commits,
                (clients * requests) as u64
            );
            Some((status.group_syncs, status.single_commits))
        }
        _ => None,
    };
    drop(store);
    let reopen_started = Instant::now();
    let store = open(path).unwrap();
    let reopened = Instant::now();
    let mut verified = 0;
    let mut after: Option<Vec<u8>> = None;
    loop {
        let page = match &store {
            Writer::Ordinary(s) => s.scan(after.as_deref(), None, 256),
            Writer::Economy { store, .. } => store.scan(after.as_deref(), None, 256),
        }
        .unwrap();
        if page.is_empty() {
            break;
        }
        for (key, value) in page {
            let (expected_key, expected_value) = entry(verified);
            assert_eq!(key, expected_key);
            assert_eq!(value, expected_value);
            verified += 1;
            after = Some(key);
        }
    }
    assert_eq!(verified, clients * requests * batch);
    VerifiedRun {
        group_counts,
        timing: result,
        pre_reopen_peak_rss_kib,
        reopen_ns: reopened.duration_since(reopen_started).as_nanos(),
        verify_ns: reopened.elapsed().as_nanos(),
    }
}

fn sqlite_connection(path: &Path, busy_timeout: Duration) -> rusqlite::Result<Connection> {
    let conn = Connection::open(path)?;
    conn.busy_timeout(busy_timeout)?;
    conn.execute_batch(
        "PRAGMA synchronous=FULL; PRAGMA fullfsync=ON; PRAGMA checkpoint_fullfsync=ON;",
    )?;
    Ok(conn)
}

fn sqlite(
    path: &Path,
    clients: usize,
    requests: usize,
    batch: usize,
    mixed: bool,
    streamed: bool,
    busy_timeout: Duration,
) -> VerifiedRun {
    let keeper = sqlite_connection(path, busy_timeout).unwrap();
    keeper
        .execute_batch("PRAGMA journal_mode=WAL; CREATE TABLE kv (k BLOB PRIMARY KEY, v BLOB NOT NULL) WITHOUT ROWID;")
        .unwrap();
    let result = sample(
        clients,
        requests,
        batch,
        streamed,
        |batch, ready, start, entries| {
            // Always reach both barriers, including when a client fails to open.
            let connection = sqlite_connection(path, busy_timeout).and_then(|conn| {
                let mode: String = conn.query_row("PRAGMA journal_mode", [], |row| row.get(0))?;
                let sync: i64 = conn.query_row("PRAGMA synchronous", [], |row| row.get(0))?;
                if mode != "wal" || sync != 2 {
                    return Err(rusqlite::Error::InvalidQuery);
                }
                Ok(conn)
            });
            let mut prepared = connection
                .as_ref()
                .map(|conn| conn.prepare("INSERT INTO kv VALUES (?, ?)"));
            let mut reader = mixed.then(|| {
                connection
                    .as_ref()
                    .map(|conn| conn.prepare("SELECT v FROM kv WHERE k = ?"))
            });
            measure(
                ready,
                start,
                entries,
                batch,
                |request| {
                    let connection = connection.as_ref().unwrap();
                    let prepared = prepared.as_mut().unwrap().as_mut().unwrap();
                    if batch > 1 {
                        connection.execute_batch("BEGIN IMMEDIATE").unwrap();
                    }
                    for (key, value) in request {
                        assert_eq!(
                            prepared
                                .execute(params![key.as_slice(), value.as_slice()])
                                .unwrap(),
                            1
                        );
                    }
                    if batch > 1 {
                        connection.execute_batch("COMMIT").unwrap();
                    }
                },
                mixed.then_some(|(key, value): &Entry| {
                    let reader = reader.as_mut().unwrap().as_mut().unwrap().as_mut().unwrap();
                    reader
                        .query_row([key.as_slice()], |row| {
                            assert_eq!(row.get_ref(0)?.as_blob()?, value.as_slice());
                            Ok(())
                        })
                        .unwrap();
                }),
            )
        },
    );
    let pre_reopen_peak_rss_kib = peak_rss_kib();
    drop(keeper);
    let reopen_started = Instant::now();
    let conn = sqlite_connection(path, busy_timeout).unwrap();
    let reopened = Instant::now();
    let mut statement = conn.prepare("SELECT k,v FROM kv ORDER BY k").unwrap();
    let mut rows = statement.query([]).unwrap();
    for i in 0..clients * requests * batch {
        let row = rows.next().unwrap().unwrap();
        let (key, value) = entry(i);
        assert_eq!(row.get_ref(0).unwrap().as_blob().unwrap(), key);
        assert_eq!(row.get_ref(1).unwrap().as_blob().unwrap(), value);
    }
    assert!(rows.next().unwrap().is_none());
    VerifiedRun {
        group_counts: None,
        timing: result,
        pre_reopen_peak_rss_kib,
        reopen_ns: reopened.duration_since(reopen_started).as_nanos(),
        verify_ns: reopened.elapsed().as_nanos(),
    }
}

fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let (args, streamed) = match args.split_last() {
        Some((flag, args)) if flag == "--scale" => (args, true),
        _ => (args.as_slice(), false),
    };
    let (args, preallocated) = match args.split_last() {
        Some((flag, args)) if flag == "--preallocated" => (args, true),
        _ => (args, false),
    };
    let (args, mixed) = match args.split_last() {
        Some((flag, args)) if flag == "--read-after-write" => (args, true),
        _ => (args, false),
    };
    let [engine, clients, requests, batch] = args else {
        panic!("expected engine, clients, requests per client and keys per request")
    };
    let (clients, requests, batch): (usize, usize, usize) = (
        clients.parse().unwrap(),
        requests.parse().unwrap(),
        batch.parse().unwrap(),
    );
    assert!(matches!(clients, 1 | 3 | 4 | 8 | 16));
    let count = clients
        .checked_mul(requests)
        .and_then(|count| count.checked_mul(batch))
        .filter(|&count| (1..=MAX_SCALE_KEYS).contains(&count))
        .expect("benchmark key count outside the supported range");
    assert!(if streamed {
        (1..=1024).contains(&batch)
    } else {
        matches!((requests, batch), (1, 1) | (1000, 1) | (1, 1000))
    });
    assert!(
        !mixed || batch == 1,
        "read-after-write requires single-key requests"
    );
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("kv");
    assert!(!preallocated || engine == "emda");
    let sqlite_busy_timeout = (engine == "sqlite").then(|| {
        let seconds = match std::env::var("EMDA_BENCH_SQLITE_BUSY_TIMEOUT_SECONDS") {
            Ok(value) => value
                .parse::<u64>()
                .ok()
                .filter(|seconds| (1..=i32::MAX as u64 / 1000).contains(seconds))
                .expect("invalid SQLite busy timeout in seconds"),
            Err(std::env::VarError::NotPresent) => 15,
            Err(error) => panic!("invalid SQLite busy timeout: {error}"),
        };
        Duration::from_secs(seconds)
    });
    let point = engine == "economy-point";
    assert!(
        !point || batch == 1,
        "grouped point writes require single-key requests"
    );
    if engine == "economy" || point {
        // Bootstrap once outside the timer, never when verifying the reopen.
        let initial = path.join("initial.emda-cp");
        let digest = Store::open(&path).unwrap().checkpoint_to(&initial).unwrap();
        CheckpointStore::open(&path, &initial, &digest)
            .unwrap()
            .rollover_managed(path.join("base.emda-cp"))
            .unwrap();
        std::fs::remove_file(initial).unwrap();
    }
    let run = match engine.as_str() {
        "emda" => emda(&path, clients, requests, batch, mixed, streamed, |path| {
            if preallocated {
                #[cfg(target_os = "linux")]
                {
                    let ceiling = if streamed {
                        (count as u64 * 160 + (2 << 20)).max(8 << 20)
                    } else {
                        8 << 20
                    };
                    return Store::open_preallocated(path, 2 << 20, ceiling)
                        .map(Box::new)
                        .map(Writer::Ordinary);
                }
                #[cfg(not(target_os = "linux"))]
                panic!("the preallocated log benchmark requires Linux");
            }
            Store::open(path).map(Box::new).map(Writer::Ordinary)
        }),
        "economy" | "economy-point" => {
            emda(&path, clients, requests, batch, mixed, streamed, |path| {
                Writer::economy(path, point)
            })
        }
        "sqlite" => sqlite(
            &path,
            clients,
            requests,
            batch,
            mixed,
            streamed,
            sqlite_busy_timeout.expect("SQLite busy timeout"),
        ),
        _ => panic!("unknown engine"),
    };
    // Preserve the larger observation if Linux reports a lower VmHWM later.
    let peak_rss_kib = peak_rss_kib().max(run.pre_reopen_peak_rss_kib);
    let (elapsed, samples) = run.timing;
    let (writes, reads): (Vec<_>, Vec<_>) =
        samples.into_iter().map(|s| (s.writes, s.reads)).unzip();
    let mut result = json!({"engine":engine,"clients":clients,"requests_per_client":requests,"keys_per_request":batch,
               "verified_after_reopen":count,"wall_ns":elapsed,"samples_ns":writes,
               "peak_rss_kib":peak_rss_kib,"pre_reopen_peak_rss_kib":run.pre_reopen_peak_rss_kib,
               "reopen_ns":run.reopen_ns,"verify_ns":run.verify_ns,
               "reopen_verify_ns":run.reopen_ns + run.verify_ns,"sqlite_version":(engine == "sqlite").then(rusqlite::version)});
    if let Some((syncs, singles)) = run.group_counts {
        result["single_commits"] = json!(singles);
        result["group_syncs"] = json!(syncs);
    }
    if mixed {
        result["read_samples_ns"] = json!(reads);
    }
    if let Some(timeout) = sqlite_busy_timeout {
        result["sqlite_busy_timeout_seconds"] = json!(timeout.as_secs());
    }
    println!("{result}");
}
