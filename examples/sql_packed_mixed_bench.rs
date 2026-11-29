//! Measures one durable SQL update followed by a prepared analytical filter.
use database_engine::{DocumentDatabase, SqlDatabase, SqlLimits, SqlOutcome, SqlValue, Store};
use rusqlite::Connection;
use serde::Serialize;
use serde_json::json;
use std::os::unix::fs::MetadataExt;
use std::path::Path;
use std::sync::Barrier;
use std::time::Instant;

const ROWS: i64 = 50_000;
const STEPS: i64 = 2_300;
const UPDATE: &str = "UPDATE events SET val=? WHERE id=?";
const FILTER: &str = "SELECT COUNT(*), SUM(val) FROM events WHERE active=TRUE";
const KEY: [u8; 32] = [53; 32];
const READERS: usize = 4;
const CONCURRENT_ROWS: i64 = 15_000;
const OVERLAP_ROWS: i64 = 12_500;
const UPDATE_RANGE: &str = "UPDATE events SET val=1 WHERE id>=? AND id<? AND active=TRUE";
const WAVES: i64 = 72;
const CHANGES_PER_WAVE: i64 = 32;

#[derive(Serialize)]
struct Sample {
    update_us: f64,
    filter_us: f64,
    published: bool,
}

fn main() {
    let mode = std::env::args()
        .nth(1)
        .expect("ordinary, packed, sqlite, or an available -concurrent or -overlap mode");
    let root = tempfile::tempdir().unwrap();
    match mode.as_str() {
        "ordinary"
        | "packed"
        | "ordinary-concurrent"
        | "packed-concurrent"
        | "ordinary-overlap"
        | "packed-overlap" => emda(root.path(), &mode),
        "sqlite" => sqlite(root.path()),
        "sqlite-overlap" => sqlite_overlap(root.path()),
        _ => panic!("unexpected mode: {mode}"),
    }
}

fn emda(root: &Path, mode: &str) {
    let packed = mode.starts_with("packed");
    let concurrent = mode.ends_with("-concurrent");
    let overlap = mode.ends_with("-overlap");
    let row_count = if overlap {
        OVERLAP_ROWS
    } else if concurrent {
        CONCURRENT_ROWS
    } else {
        ROWS
    };
    let path = root.join("store");
    let projection = root.join("events.pack");
    let store = Store::open(&path).unwrap();
    let db = sql_database(&store);
    db.execute(
        "CREATE TABLE events (id INTEGER PRIMARY KEY, val INTEGER NOT NULL, active BOOLEAN NOT NULL)",
        &[],
    )
    .unwrap();
    for base in (0..row_count).step_by(250) {
        let rows = (base..base + 250)
            .map(|id| {
                let value = if concurrent || overlap { 0 } else { id % 1024 };
                format!("({id},{value},{})", id % 5 == 0)
            })
            .collect::<Vec<_>>()
            .join(",");
        db.execute(&format!("INSERT INTO events VALUES {rows}"), &[])
            .unwrap();
    }
    let activation_us = packed.then(|| {
        let start = Instant::now();
        assert!(db.enable_packed_scans("events", &projection, KEY).unwrap());
        start.elapsed().as_secs_f64() * 1e6
    });
    if concurrent || overlap {
        let pack_path = packed.then_some(projection.as_path());
        let samples = if overlap {
            json!(emda_overlap(&db, pack_path))
        } else {
            json!(concurrent_waves(&db, pack_path))
        };
        let artifact = packed.then(|| std::fs::read(&projection).unwrap());
        drop(db);
        drop(store);
        let store = Store::open(&path).unwrap();
        let db = sql_database(&store);
        if let Some(artifact) = artifact {
            assert!(db.enable_packed_scans("events", &projection, KEY).unwrap());
            assert_eq!(std::fs::read(&projection).unwrap(), artifact);
        }
        assert_eq!(
            query_emda(&db, &db.prepare(FILTER).unwrap()),
            (row_count / 5, WAVES * CHANGES_PER_WAVE),
        );
        println!(
            "{}",
            json!({"mode": mode, "samples": samples, "activation_us": activation_us})
        );
        return;
    }
    let mut previous_inode = packed.then(|| projection.metadata().unwrap().ino());
    let update = db.prepare(UPDATE).unwrap();
    let filter = db.prepare(FILTER).unwrap();
    let samples = sample(
        |id, new_value| {
            assert_eq!(
                db.execute_prepared(
                    &update,
                    &[SqlValue::Integer(new_value), SqlValue::Integer(id)],
                )
                .unwrap(),
                SqlOutcome::Updated { rows: 1 },
            );
        },
        || query_emda(&db, &filter),
        || {
            let Some(previous) = previous_inode.as_mut() else {
                return false;
            };
            let current = projection.metadata().unwrap().ino();
            let changed = *previous != current;
            *previous = current;
            changed
        },
    );
    assert!(db.packed_scan_publication_error().is_none());
    let probe = packed.then(|| {
        assert_eq!(samples.iter().filter(|sample| sample.published).count(), 2);
        std::fs::read(&projection).unwrap()
    });
    drop(db);
    drop(store);
    let start = Instant::now();
    let store = Store::open(&path).unwrap();
    let db = sql_database(&store);
    let reopen_us = start.elapsed().as_secs_f64() * 1e6;
    let attach_us = probe.map(|bytes| {
        let start = Instant::now();
        assert!(db.enable_packed_scans("events", &projection, KEY).unwrap());
        let elapsed = start.elapsed().as_secs_f64() * 1e6;
        assert_eq!(std::fs::read(&projection).unwrap(), bytes);
        elapsed
    });
    let filter = db.prepare(FILTER).unwrap();
    let start = Instant::now();
    let actual = query_emda(&db, &filter);
    let first_filter_us = start.elapsed().as_secs_f64() * 1e6;
    assert_eq!(actual, (ROWS / 5, initial_sum() + STEPS));
    println!(
        "{}",
        json!({
            "mode": if packed { "packed" } else { "ordinary" },
            "samples": samples, "activation_us": activation_us, "reopen_us": reopen_us,
            "attach_us": attach_us, "first_filter_us": first_filter_us,
        })
    );
}

#[derive(Serialize)]
struct Wave {
    update_us: f64,
    reads_us: [f64; READERS],
    published: bool,
}

fn concurrent_waves(db: &SqlDatabase<'_>, projection: Option<&Path>) -> Vec<Wave> {
    let update = db.prepare(UPDATE_RANGE).unwrap();
    let filter = db.prepare(FILTER).unwrap();
    let mut inode = projection.map(|p| p.metadata().unwrap().ino());
    let waves: Vec<_> = (0..WAVES)
        .map(|wave| {
            let from = wave * CHANGES_PER_WAVE * 5;
            let to = from + CHANGES_PER_WAVE * 5;
            let start = Instant::now();
            let outcome = db
                .execute_prepared(&update, &[SqlValue::Integer(from), SqlValue::Integer(to)])
                .unwrap();
            let update_us = start.elapsed().as_secs_f64() * 1e6;
            assert_eq!(
                outcome,
                SqlOutcome::Updated {
                    rows: CHANGES_PER_WAVE as usize
                }
            );
            let expected = (CONCURRENT_ROWS / 5, (wave + 1) * CHANGES_PER_WAVE);
            let begin = Barrier::new(READERS);
            let reads_us = std::thread::scope(|scope| {
                let readers = std::array::from_fn::<_, READERS, _>(|_| {
                    scope.spawn(|| {
                        begin.wait();
                        let start = Instant::now();
                        let result = query_emda(db, &filter);
                        let elapsed = start.elapsed().as_secs_f64() * 1e6;
                        assert_eq!(result, expected);
                        elapsed
                    })
                });
                readers.map(|reader| reader.join().unwrap())
            });
            let published = projection
                .zip(inode.as_mut())
                .is_some_and(|(path, previous)| {
                    let current = path.metadata().unwrap().ino();
                    let changed = current != *previous;
                    *previous = current;
                    changed
                });
            Wave {
                update_us,
                reads_us,
                published,
            }
        })
        .collect();
    assert!(db.packed_scan_publication_error().is_none());
    assert_eq!(
        waves.iter().filter(|wave| wave.published).count(),
        if projection.is_some() { 2 } else { 0 }
    );
    waves
}

fn sql_database(store: &Store) -> SqlDatabase<'_> {
    store
        .set_transaction_snapshot_limits(ROWS as usize + 128, 8 << 20)
        .unwrap();
    SqlDatabase::with_limits(
        DocumentDatabase::new(store),
        SqlLimits {
            max_visited_rows: 131_072,
            ..SqlLimits::default()
        },
    )
    .unwrap()
}

fn query_emda(db: &SqlDatabase<'_>, filter: &database_engine::SqlStatement) -> (i64, i64) {
    aggregate(db.execute_prepared(filter, &[]).unwrap())
}

fn aggregate(outcome: SqlOutcome) -> (i64, i64) {
    let SqlOutcome::Rows { rows, .. } = outcome else {
        panic!("expected aggregate row");
    };
    let [SqlValue::Integer(count), SqlValue::Integer(sum)] = rows[0].as_slice() else {
        panic!("expected integer aggregates");
    };
    (*count, *sum)
}

#[derive(Serialize)]
struct ReadAttempt {
    elapsed_us: f64,
    outcome: &'static str,
    overlaps_write: bool,
}

#[derive(Serialize)]
struct OverlapWave {
    update_us: f64,
    reads: [ReadAttempt; READERS],
    settle_us: f64,
    published: bool,
}

fn overlap_waves(
    mut update: impl FnMut(i64, i64),
    read: impl Fn(usize) -> Option<(i64, i64)> + Sync,
    mut settle: impl FnMut() -> (i64, i64),
    projection: Option<&Path>,
) -> Vec<OverlapWave> {
    let mut inode = projection.map(|p| p.metadata().unwrap().ino());
    let waves: Vec<_> = (0..WAVES)
        .map(|wave| {
            let from = wave * CHANGES_PER_WAVE * 5;
            let to = from + CHANGES_PER_WAVE * 5;
            let before = (OVERLAP_ROWS / 5, wave * CHANGES_PER_WAVE);
            let after = (OVERLAP_ROWS / 5, (wave + 1) * CHANGES_PER_WAVE);
            let begin = Barrier::new(READERS + 1);
            let (update_us, reads) = std::thread::scope(|scope| {
                let readers = std::array::from_fn::<_, READERS, _>(|index| {
                    let (begin, read) = (&begin, &read);
                    scope.spawn(move || {
                        begin.wait();
                        let start = Instant::now();
                        let result = read(index);
                        (start, Instant::now(), result)
                    })
                });
                begin.wait();
                let start = Instant::now();
                update(from, to);
                let finish = Instant::now();
                let reads = readers.map(|reader| {
                    let (read_start, read_finish, result) = reader.join().unwrap();
                    let outcome = match result {
                        Some(row) if row == before => "before",
                        Some(row) if row == after => "after",
                        None => "conflict",
                        other => {
                            panic!("invalid aggregate: {other:?}; expected {before:?} or {after:?}")
                        }
                    };
                    ReadAttempt {
                        elapsed_us: (read_finish - read_start).as_secs_f64() * 1e6,
                        outcome,
                        overlaps_write: read_start < finish && start < read_finish,
                    }
                });
                ((finish - start).as_secs_f64() * 1e6, reads)
            });
            let start = Instant::now();
            let result = settle();
            let settle_us = start.elapsed().as_secs_f64() * 1e6;
            assert_eq!(result, after);
            let published = projection
                .zip(inode.as_mut())
                .is_some_and(|(path, previous)| {
                    let current = path.metadata().unwrap().ino();
                    let changed = current != *previous;
                    *previous = current;
                    changed
                });
            OverlapWave {
                update_us,
                reads,
                settle_us,
                published,
            }
        })
        .collect();
    assert_eq!(
        waves.iter().filter(|wave| wave.published).count(),
        if projection.is_some() { 2 } else { 0 }
    );
    waves
}

fn emda_overlap(db: &SqlDatabase<'_>, projection: Option<&Path>) -> Vec<OverlapWave> {
    let update = db.prepare(UPDATE_RANGE).unwrap();
    let filter = db.prepare(FILTER).unwrap();
    let samples = overlap_waves(
        |from, to| {
            assert_eq!(
                db.execute_prepared(&update, &[SqlValue::Integer(from), SqlValue::Integer(to)])
                    .unwrap(),
                SqlOutcome::Updated {
                    rows: CHANGES_PER_WAVE as usize
                },
            );
        },
        |_| match db.execute_prepared(&filter, &[]) {
            Ok(result) => Some(aggregate(result)),
            Err(database_engine::SqlError::Conflict(_)) => None,
            Err(error) => panic!("unexpected read failure: {error}"),
        },
        || query_emda(db, &filter),
        projection,
    );
    assert!(db.packed_scan_publication_error().is_none());
    samples
}

fn sqlite_overlap(root: &Path) {
    use std::sync::Mutex;

    let path = root.join("events.sqlite");
    let writer = Connection::open(&path).unwrap();
    let wal: String = writer
        .query_row("PRAGMA journal_mode=WAL", [], |row| row.get(0))
        .unwrap();
    assert_eq!(wal, "wal");
    writer.execute_batch(
        "PRAGMA synchronous=FULL; PRAGMA fullfsync=ON; PRAGMA checkpoint_fullfsync=ON;
         PRAGMA cache_size=-8192; PRAGMA mmap_size=0;
         CREATE TABLE events (id INTEGER PRIMARY KEY, val INTEGER NOT NULL, active BOOLEAN NOT NULL);",
    ).unwrap();
    writer
        .execute(
            "WITH RECURSIVE ids(id) AS (VALUES(0) UNION ALL SELECT id+1 FROM ids WHERE id+1 < ?)
         INSERT INTO events SELECT id,0,id%5=0 FROM ids",
            [OVERLAP_ROWS],
        )
        .unwrap();
    let readers = std::array::from_fn::<_, READERS, _>(|_| {
        let connection = Connection::open(&path).unwrap();
        connection
            .execute_batch("PRAGMA cache_size=-8192; PRAGMA mmap_size=0;")
            .unwrap();
        assert_eq!(sqlite_filter(&connection), (OVERLAP_ROWS / 5, 0));
        Mutex::new(connection)
    });
    let mut update = writer.prepare(UPDATE_RANGE).unwrap();
    let samples = overlap_waves(
        |from, to| {
            assert_eq!(
                update.execute([from, to]).unwrap(),
                CHANGES_PER_WAVE as usize
            )
        },
        |index| Some(sqlite_filter(&readers[index].lock().unwrap())),
        || sqlite_filter(&writer),
        None,
    );
    drop(update);
    drop(readers);
    writer.close().unwrap();
    let reopened = Connection::open(&path).unwrap();
    assert_eq!(
        sqlite_filter(&reopened),
        (OVERLAP_ROWS / 5, WAVES * CHANGES_PER_WAVE)
    );
    println!(
        "{}",
        json!({"mode": "sqlite-overlap", "samples": samples, "version": rusqlite::version()})
    );
}

fn sqlite_filter(db: &Connection) -> (i64, i64) {
    db.prepare_cached(FILTER)
        .unwrap()
        .query_row([], |row| Ok((row.get(0)?, row.get(1)?)))
        .unwrap()
}

fn sqlite(root: &Path) {
    let path = root.join("events.sqlite");
    let db = Connection::open(&path).unwrap();
    let wal: String = db
        .query_row("PRAGMA journal_mode=WAL", [], |row| row.get(0))
        .unwrap();
    assert_eq!(wal, "wal");
    db.execute_batch(
        "PRAGMA synchronous=FULL; PRAGMA fullfsync=ON; PRAGMA checkpoint_fullfsync=ON;
         PRAGMA cache_size=-8192; PRAGMA mmap_size=0;
         CREATE TABLE events (id INTEGER PRIMARY KEY, val INTEGER NOT NULL, active BOOLEAN NOT NULL);
         WITH RECURSIVE ids(id) AS (VALUES(0) UNION ALL SELECT id+1 FROM ids WHERE id+1 < 50000)
         INSERT INTO events SELECT id,id%1024,id%5=0 FROM ids;",
    ).unwrap();
    let mut update = db.prepare(UPDATE).unwrap();
    let mut filter = db.prepare(FILTER).unwrap();
    let samples = sample(
        |id, value| assert_eq!(update.execute([value, id]).unwrap(), 1),
        || {
            filter
                .query_row([], |row| Ok((row.get(0)?, row.get(1)?)))
                .unwrap()
        },
        || false,
    );
    drop(update);
    drop(filter);
    db.close().unwrap();
    let start = Instant::now();
    let db = Connection::open(&path).unwrap();
    let reopen_us = start.elapsed().as_secs_f64() * 1e6;
    let mut filter = db.prepare(FILTER).unwrap();
    let start = Instant::now();
    let actual: (i64, i64) = filter
        .query_row([], |row| Ok((row.get(0)?, row.get(1)?)))
        .unwrap();
    let first_filter_us = start.elapsed().as_secs_f64() * 1e6;
    assert_eq!(actual, (ROWS / 5, initial_sum() + STEPS));
    println!(
        "{}",
        json!({
            "mode": "sqlite", "samples": samples, "version": rusqlite::version(),
            "journal_mode": wal, "synchronous": "FULL", "fullfsync": true,
            "reopen_us": reopen_us, "first_filter_us": first_filter_us,
        })
    );
}

fn initial_sum() -> i64 {
    (0..ROWS).step_by(5).map(|id| id % 1024).sum()
}

fn sample(
    mut update: impl FnMut(i64, i64),
    mut query: impl FnMut() -> (i64, i64),
    mut published: impl FnMut() -> bool,
) -> Vec<Sample> {
    let initial = initial_sum();
    let count = ROWS / 5;
    assert_eq!(query(), (count, initial));
    (0..STEPS)
        .map(|index| {
            let id = 5 * index;
            let start = Instant::now();
            update(id, id % 1024 + 1);
            let update_us = start.elapsed().as_secs_f64() * 1e6;
            let start = Instant::now();
            let result = query();
            let filter_us = start.elapsed().as_secs_f64() * 1e6;
            assert_eq!(result, (count, initial + index + 1));
            Sample {
                update_us,
                filter_us,
                published: published(),
            }
        })
        .collect()
}
