use database_engine::{DocumentDatabase, SqlDatabase, SqlOutcome, SqlValue, Store};
#[test]
fn one_row() {
    let dir = tempfile::tempdir().unwrap();
    let store = Store::open(dir.path().join("db")).unwrap();
    let db = SqlDatabase::new(DocumentDatabase::new(&store));
    db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)", &[])
        .unwrap();
    let value = SqlValue::Text("v".repeat(4096));
    for i in 0..512 {
        db.execute(
            "INSERT INTO t VALUES (?,?)",
            &[SqlValue::Integer(i), value.clone()],
        )
        .unwrap();
    }
    let sql = format!(
        "SELECT id FROM t ORDER BY {} LIMIT 1 OFFSET 511",
        ["v"; 64].join(",")
    );
    assert_eq!(
        db.execute(&sql, &[]).unwrap(),
        SqlOutcome::Rows {
            columns: vec!["id".to_string()],
            rows: vec![vec![SqlValue::Integer(511)]]
        }
    );
}
