//! Compare durable insert requests in embedded EMDA SQL and SQLite.
//!
//! durable_sql_write_bench <emda|sqlite> <clients> <requests-per-client> <rows-per-request>
use database_engine::{DocumentDatabase, SqlDatabase, SqlOutcome, SqlValue, Store};
use rusqlite::{Connection, params};
use serde_json::json;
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
    let (wall_ns, samples) = match engine.as_str() {
        "emda" => emda(&path, clients, requests, batch, rows),
        "sqlite" => sqlite(&path, clients, requests, batch, rows),
        _ => panic!("unknown engine"),
    };
    println!(
        "{}",
        json!({"engine":engine,"clients":clients,"requests_per_client":requests,"rows_per_request":batch,
        "verified_rows_after_reopen":rows,"wall_ns":wall_ns,"client_samples_ns":samples})
    );
}

fn drive(
    clients: usize,
    requests: usize,
    batch: usize,
    worker: impl Fn(usize, &Barrier, &Barrier, usize, usize) -> Vec<u128> + Sync,
) -> (u128, Vec<Vec<u128>>) {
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
) -> (u128, Vec<Vec<u128>>) {
    let store = Store::open(path).unwrap();
    let db = SqlDatabase::new(DocumentDatabase::new(&store));
    db.execute(DDL, &[]).unwrap();
    let stats = drive(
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
    drop(store);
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
) -> (u128, Vec<Vec<u128>>) {
    let conn = sqlite_connection(path);
    conn.execute_batch("PRAGMA journal_mode=WAL;").unwrap();
    conn.execute_batch(DDL).unwrap();
    let stats = drive(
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
    drop(conn);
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
