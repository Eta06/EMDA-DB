//! Isolate prepared SQL point reads from durable writes on both store types.
use database_engine::{
    CheckpointStore, DocumentDatabase, SqlDatabase, SqlOutcome, SqlValue, Store,
};
use serde_json::json;
use std::time::Instant;

const ROWS: usize = 4096;
const SAMPLES: usize = 8192;

fn main() {
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("store");
    let checkpoint = root.path().join("checkpoint");
    let store = Store::open(&path).unwrap();
    let db = SqlDatabase::new(DocumentDatabase::new(&store));
    db.execute(
        "CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT, score REAL, flag BOOLEAN)",
        &[],
    )
    .unwrap();
    let insert = db.prepare("INSERT INTO items VALUES (?, ?, ?, ?)").unwrap();
    for base in (0..ROWS).step_by(128) {
        db.transaction(|tx| {
            for id in base..(base + 128).min(ROWS) {
                let value = expected(id);
                tx.execute_prepared(&insert, &value)?;
            }
            Ok(())
        })
        .unwrap();
    }
    let digest = store.checkpoint_to(&checkpoint).unwrap();
    measure(&db, "ordinary");
    drop(db);
    drop(store);
    let store = CheckpointStore::open(&path, &checkpoint, &digest).unwrap();
    measure(
        &SqlDatabase::new(DocumentDatabase::with_checkpoint_store(&store)),
        "checkpoint",
    );
}

fn expected(id: usize) -> Vec<SqlValue> {
    let name = if id % 2 == 0 {
        format!("name-{id}")
    } else {
        format!("name-\"{id}")
    };
    vec![
        SqlValue::Integer(id as i64),
        SqlValue::Text(name),
        SqlValue::Real(id as f64 * 0.25 + 0.5),
        SqlValue::Boolean(id % 3 == 0),
    ]
}

fn measure(db: &SqlDatabase<'_>, backend: &str) {
    let query = db
        .prepare("SELECT id, name, score, flag FROM items WHERE id = ?")
        .unwrap();
    for (label, class) in [("flat", 0), ("escaped", 1)] {
        let mut samples_ns = Vec::with_capacity(SAMPLES);
        for sequence in 0..SAMPLES + ROWS / 2 {
            let id = ((sequence * 7919) % (ROWS / 2)) * 2 + class;
            let params = [SqlValue::Integer(id as i64)];
            let start = Instant::now();
            let result = db.execute_prepared(&query, &params).unwrap();
            let elapsed = start.elapsed().as_nanos();
            let SqlOutcome::Rows { rows, .. } = result else {
                panic!("expected rows")
            };
            assert_eq!(rows, [expected(id)]);
            if sequence >= ROWS / 2 {
                samples_ns.push(elapsed);
            }
        }
        println!(
            "{}",
            json!({"backend":backend, "shape":label, "rows":ROWS, "samples_ns":samples_ns})
        );
    }
}
