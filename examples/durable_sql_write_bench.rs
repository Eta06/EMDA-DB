//! Compare durable insert requests in embedded EMDA SQL and SQLite.
//!
//! durable_sql_write_bench <emda|sqlite> <clients> <requests-per-client> <rows-per-request>
use database_engine::{DocumentDatabase, SqlDatabase, SqlOutcome, SqlValue, Store};
use rusqlite::{Connection, params};
use serde::Serialize;
use serde_json::json;
use std::collections::BTreeMap;
use std::fs;
use std::path::Path;
use std::sync::Barrier;
use std::thread;
use std::time::{Duration, Instant};

const DDL: &str = "CREATE TABLE items (id INTEGER PRIMARY KEY, val INTEGER NOT NULL)";
const INSERT: &str = "INSERT INTO items VALUES (?, ?)";

fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let [engine, clients, requests, batch] = args.as_slice() else {
        panic!("expected engine, clients, requests per client and rows per request")
    };
    let (clients, requests, batch): (usize, usize, usize) = (
        clients.parse().unwrap(),
        requests.parse().unwrap(),
        batch.parse().unwrap(),
    );
    assert!(matches!(clients, 1 | 3));
    assert!(matches!((requests, batch), (1, 1) | (1000, 1) | (1, 1000)));
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("data");
    let rows = clients * requests * batch;
    let (stats, storage) = match engine.as_str() {
        "emda" => emda(&path, clients, requests, batch, rows),
        "sqlite" => sqlite(&path, clients, requests, batch, rows),
        _ => panic!("unknown engine"),
    };
    println!(
        "{}",
        json!({"engine":engine,"clients":clients,"requests_per_client":requests,"rows_per_request":batch,
        "verified_rows_after_reopen":rows,"wall_ns":stats.0,"client_samples_ns":stats.1,
        "storage":storage})
    );
}

type Timing = (u128, Vec<Vec<u128>>);

#[derive(Serialize)]
struct FileUsage {
    logical_bytes: u64,
    allocated_bytes: Option<u64>,
}

#[derive(Serialize)]
struct StorageUsage {
    before_requests: BTreeMap<String, FileUsage>,
    after_requests: BTreeMap<String, FileUsage>,
    after_close: BTreeMap<String, FileUsage>,
    linux_process_io_delta: Option<BTreeMap<String, u64>>,
}

fn file_usage(root: &Path) -> BTreeMap<String, FileUsage> {
    fn visit(root: &Path, directory: &Path, files: &mut BTreeMap<String, FileUsage>) {
        for entry in fs::read_dir(directory).unwrap() {
            let entry = entry.unwrap();
            let path = entry.path();
            let metadata = entry.metadata().unwrap();
            if metadata.is_dir() {
                visit(root, &path, files);
            } else if metadata.is_file() {
                #[cfg(unix)]
                let allocated_bytes = {
                    use std::os::unix::fs::MetadataExt;
                    Some(metadata.blocks() * 512)
                };
                #[cfg(not(unix))]
                let allocated_bytes = None;
                files.insert(
                    path.strip_prefix(root).unwrap().display().to_string(),
                    FileUsage {
                        logical_bytes: metadata.len(),
                        allocated_bytes,
                    },
                );
            }
        }
    }

    let mut files = BTreeMap::new();
    visit(root, root, &mut files);
    files
}

fn linux_process_io() -> Option<BTreeMap<String, u64>> {
    if !cfg!(target_os = "linux") {
        return None;
    }
    let contents = fs::read_to_string("/proc/self/io").ok()?;
    ["read_bytes", "write_bytes", "cancelled_write_bytes"]
        .into_iter()
        .map(|field| {
            let value = contents.lines().find_map(|line| {
                let (name, value) = line.split_once(':')?;
                (name == field).then_some(value)
            })?;
            Some((field.to_owned(), value.trim().parse().ok()?))
        })
        .collect()
}

fn measure_storage(
    path: &Path,
    before_requests: BTreeMap<String, FileUsage>,
    before_io: Option<BTreeMap<String, u64>>,
    timing: Timing,
    close: impl FnOnce(),
) -> (Timing, StorageUsage) {
    let root = path.parent().unwrap();
    let after_io = linux_process_io();
    let after_requests = file_usage(root);
    close();
    let linux_process_io_delta = before_io.zip(after_io).map(|(before, after)| {
        after
            .into_iter()
            .map(|(key, value)| {
                let delta = value.checked_sub(before[&key]).unwrap();
                (key, delta)
            })
            .collect()
    });
    (
        timing,
        StorageUsage {
            before_requests,
            after_requests,
            after_close: file_usage(root),
            linux_process_io_delta,
        },
    )
}

fn drive(
    clients: usize,
    requests: usize,
    batch: usize,
    worker: impl Fn(usize, &Barrier, &Barrier, usize, usize) -> Vec<u128> + Sync,
) -> Timing {
    let ready = Barrier::new(clients + 1);
    let start = Barrier::new(clients + 1);
    thread::scope(|scope| {
        let handles: Vec<_> = (0..clients)
            .map(|client| {
                let worker = &worker;
                let ready = &ready;
                let start = &start;
                scope.spawn(move || worker(client, ready, start, requests, batch))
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

fn sample(
    client: usize,
    ready: &Barrier,
    start: &Barrier,
    requests: usize,
    batch: usize,
    mut insert: impl FnMut(std::ops::Range<i64>),
) -> Vec<u128> {
    let mut samples = Vec::with_capacity(requests);
    ready.wait();
    start.wait();
    for request in 0..requests {
        let first = ((client * requests + request) * batch) as i64;
        let begin = Instant::now();
        insert(first..first + batch as i64);
        samples.push(begin.elapsed().as_nanos());
    }
    samples
}

fn emda(
    path: &Path,
    clients: usize,
    requests: usize,
    batch: usize,
    rows: usize,
) -> (Timing, StorageUsage) {
    let store = Store::open(path).unwrap();
    let db = SqlDatabase::new(DocumentDatabase::new(&store));
    db.execute(DDL, &[]).unwrap();
    let before = file_usage(path.parent().unwrap());
    let io = linux_process_io();
    let timing = drive(
        clients,
        requests,
        batch,
        |client, ready, start, requests, batch| {
            let prepared = db.prepare(INSERT).unwrap();
            sample(client, ready, start, requests, batch, |ids| {
                if batch == 1 {
                    let id = ids.start;
                    assert_eq!(
                        db.execute_prepared(
                            &prepared,
                            &[SqlValue::Integer(id), SqlValue::Integer(id * 7)]
                        )
                        .unwrap(),
                        SqlOutcome::Inserted { rows: 1 }
                    );
                } else {
                    db.transaction(|tx| {
                        for id in ids {
                            assert_eq!(
                                tx.execute_prepared(
                                    &prepared,
                                    &[SqlValue::Integer(id), SqlValue::Integer(id * 7)]
                                )?,
                                SqlOutcome::Inserted { rows: 1 }
                            );
                        }
                        Ok(())
                    })
                    .unwrap();
                }
            })
        },
    );
    drop(db);
    let stats = measure_storage(path, before, io, timing, || drop(store));
    let store = Store::open(path).unwrap();
    let db = SqlDatabase::new(DocumentDatabase::new(&store));
    let SqlOutcome::Rows { rows: actual, .. } = db
        .execute("SELECT id, val FROM items ORDER BY id", &[])
        .unwrap()
    else {
        panic!("expected verification rows")
    };
    assert_eq!(actual.len(), rows);
    for (id, row) in actual.into_iter().enumerate() {
        assert_eq!(
            row,
            [
                SqlValue::Integer(id as i64),
                SqlValue::Integer(id as i64 * 7)
            ]
        );
    }
    stats
}

fn sqlite_connection(path: &Path) -> Connection {
    let conn = Connection::open(path).unwrap();
    conn.busy_timeout(Duration::from_secs(15)).unwrap();
    conn.execute_batch(
        "PRAGMA synchronous=FULL; PRAGMA fullfsync=ON; PRAGMA checkpoint_fullfsync=ON;",
    )
    .unwrap();
    conn
}

fn sqlite(
    path: &Path,
    clients: usize,
    requests: usize,
    batch: usize,
    rows: usize,
) -> (Timing, StorageUsage) {
    let conn = sqlite_connection(path);
    conn.execute_batch("PRAGMA journal_mode=WAL;").unwrap();
    conn.execute_batch(DDL).unwrap();
    let before = file_usage(path.parent().unwrap());
    let io = linux_process_io();
    let timing = drive(
        clients,
        requests,
        batch,
        |client, ready, start, requests, batch| {
            let conn = sqlite_connection(path);
            let mut prepared = conn.prepare(INSERT).unwrap();
            sample(client, ready, start, requests, batch, |ids| {
                if batch > 1 {
                    conn.execute_batch("BEGIN IMMEDIATE").unwrap();
                }
                for id in ids {
                    assert_eq!(prepared.execute(params![id, id * 7]).unwrap(), 1);
                }
                if batch > 1 {
                    conn.execute_batch("COMMIT").unwrap();
                }
            })
        },
    );
    let stats = measure_storage(path, before, io, timing, || drop(conn));
    let conn = sqlite_connection(path);
    let mut query = conn
        .prepare("SELECT id, val FROM items ORDER BY id")
        .unwrap();
    let mut count = 0;
    let mut result = query.query([]).unwrap();
    while let Some(row) = result.next().unwrap() {
        let id: i64 = row.get(0).unwrap();
        let value: i64 = row.get(1).unwrap();
        assert_eq!((id, value), (count, count * 7));
        count += 1;
    }
    assert_eq!(count as usize, rows);
    stats
}
