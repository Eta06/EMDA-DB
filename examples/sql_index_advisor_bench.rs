//! Compare a sampled SQL workload with and without its recommended index.
use database_engine::{
    DocumentDatabase, SqlDatabase, SqlIndexWorkloadSample, SqlOutcome, SqlValue, Store,
};
use serde_json::json;
use std::path::Path;
use std::time::Instant;

const ROWS: i64 = 4096;
const READS: usize = 100;
const WRITES: i64 = 50;
const LOOKUP: &str = "SELECT id FROM items WHERE kind = ? AND price >= ? AND price < ?";
const COUNT: &str = "SELECT COUNT(*) FROM items WHERE kind = ? AND price >= ? AND price < ?";
const UPDATE: &str = "UPDATE items SET price = ? WHERE id = ?";

fn seed(db: &SqlDatabase<'_>) {
    db.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, kind INTEGER NOT NULL, price INTEGER NOT NULL)", &[]).unwrap();
    for start in (0..ROWS).step_by(100) {
        let tuples = (start..(start + 100).min(ROWS))
            .map(|id| format!("({id}, {}, {id})", id % 64))
            .collect::<Vec<_>>()
            .join(",");
        db.execute(&format!("INSERT INTO items VALUES {tuples}"), &[])
            .unwrap();
    }
}

fn log_bytes(path: &Path) -> u64 {
    path.join("records.log").metadata().unwrap().len()
}

fn elapsed_us(start: Instant) -> f64 {
    start.elapsed().as_secs_f64() * 1e6
}

fn main() {
    let root = tempfile::tempdir().unwrap();
    let scan_path = root.path().join("scan");
    let indexed_path = root.path().join("indexed");
    let scan_store = Store::open(&scan_path).unwrap();
    let indexed_store = Store::open(&indexed_path).unwrap();
    let scan = SqlDatabase::new(DocumentDatabase::new(&scan_store));
    let indexed = SqlDatabase::new(DocumentDatabase::new(&indexed_store));
    seed(&scan);
    seed(&indexed);
    let seed_bytes = log_bytes(&scan_path);
    assert_eq!(seed_bytes, log_bytes(&indexed_path));
    let bounds = [
        SqlValue::Integer(10),
        SqlValue::Integer(1000),
        SqlValue::Integer(1200),
    ];
    let recommendation = indexed
        .recommend_workload_indexes(&[
            SqlIndexWorkloadSample {
                sql: LOOKUP,
                params: &bounds,
                executions: 80,
            },
            SqlIndexWorkloadSample {
                sql: COUNT,
                params: &bounds,
                executions: 20,
            },
        ])
        .unwrap();
    assert_eq!(recommendation.len(), 1);
    assert_eq!(recommendation[0].table, "items");
    assert_eq!(recommendation[0].columns, ["kind", "price"]);
    assert_eq!(recommendation[0].executions, 100);
    let start = Instant::now();
    indexed
        .execute("CREATE INDEX advised ON items (kind, price)", &[])
        .unwrap();
    let build_us = elapsed_us(start);
    let index_bytes = log_bytes(&indexed_path) - seed_bytes;
    let before_plan = scan.execute(&format!("EXPLAIN {LOOKUP}"), &bounds).unwrap();
    let after_plan = indexed
        .execute(&format!("EXPLAIN {LOOKUP}"), &bounds)
        .unwrap();
    assert!(format!("{before_plan:?}").contains("full scan"));
    assert!(format!("{after_plan:?}").contains("index advised"));
    let mut rounds = Vec::new();
    for (block, use_index) in [false, true, true, false].into_iter().enumerate() {
        let (db, path) = if use_index {
            (&indexed, &indexed_path)
        } else {
            (&scan, &scan_path)
        };
        let mut lookup_us = Vec::new();
        let mut count_us = Vec::new();
        let mut write_us = Vec::new();
        for i in 0..READS {
            let kind = i as i64 % 64;
            let params = [
                SqlValue::Integer(kind),
                bounds[1].clone(),
                bounds[2].clone(),
            ];
            let lookup = i % 5 != 0;
            let expected: Vec<_> = (1000..1200)
                .filter(|id| id % 64 == kind)
                .map(|id| vec![SqlValue::Integer(id)])
                .collect();
            let start = Instant::now();
            let outcome = db
                .execute(if lookup { LOOKUP } else { COUNT }, &params)
                .unwrap();
            let us = elapsed_us(start);
            let SqlOutcome::Rows { rows, .. } = outcome else {
                panic!("expected query rows")
            };
            if lookup {
                assert_eq!(rows, expected);
                lookup_us.push(us);
            } else {
                assert_eq!(rows, [vec![SqlValue::Integer(expected.len() as i64)]]);
                count_us.push(us);
            }
        }
        let before = log_bytes(path);
        for id in 0..WRITES {
            let start = Instant::now();
            let outcome = db
                .execute(
                    UPDATE,
                    &[SqlValue::Integer(-1 - block as i64), SqlValue::Integer(id)],
                )
                .unwrap();
            write_us.push(elapsed_us(start));
            assert_eq!(outcome, SqlOutcome::Updated { rows: 1 });
        }
        rounds.push(json!({"indexed": use_index, "lookup_us": lookup_us, "count_us": count_us,
                          "durable_update_us": write_us, "update_log_bytes": log_bytes(path) - before}));
    }
    drop((scan, indexed));
    drop((scan_store, indexed_store));
    for (path, expected) in [(&scan_path, -4), (&indexed_path, -3)] {
        let store = Store::open(path).unwrap();
        let db = SqlDatabase::new(DocumentDatabase::new(&store));
        let outcome = db
            .execute("SELECT price FROM items WHERE id < 50", &[])
            .unwrap();
        let SqlOutcome::Rows { rows, .. } = outcome else {
            panic!("expected rows")
        };
        assert_eq!(
            rows,
            vec![vec![SqlValue::Integer(expected)]; WRITES as usize]
        );
    }
    println!(
        "{}",
        json!({"rows": ROWS, "seed_log_bytes": seed_bytes, "index_log_bytes": index_bytes,
                         "index_build_us": build_us, "rounds": rounds})
    );
}
