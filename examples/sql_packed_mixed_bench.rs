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
        .expect("ordinary, packed, sqlite, ordinary-concurrent, or packed-concurrent");
    let root = tempfile::tempdir().unwrap();
    match mode.as_str() {
        "ordinary" | "packed" | "ordinary-concurrent" | "packed-concurrent" => {
            emda(root.path(), &mode)
        }
        "sqlite" => sqlite(root.path()),
        _ => panic!("unexpected mode: {mode}"),
    }
}

fn emda(root: &Path, mode: &str) {
    let packed = mode.starts_with("packed");
    let concurrent = mode.ends_with("-concurrent");
    let row_count = if concurrent { CONCURRENT_ROWS } else { ROWS };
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
                let value = if concurrent { 0 } else { id % 1024 };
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
    if concurrent {
        let samples = concurrent_waves(&db, packed.then_some(projection.as_path()));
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
            (CONCURRENT_ROWS / 5, WAVES * CHANGES_PER_WAVE),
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
    let update = db
        .prepare("UPDATE events SET val=1 WHERE id>=? AND id<? AND active=TRUE")
        .unwrap();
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
    let SqlOutcome::Rows { rows, .. } = db.execute_prepared(filter, &[]).unwrap() else {
        panic!("expected aggregate row");
    };
    let [SqlValue::Integer(count), SqlValue::Integer(sum)] = rows[0].as_slice() else {
        panic!("expected integer aggregates");
    };
    (*count, *sum)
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
