//! An isolated SQL view shares one delta store with raw keys, public document
//! collections and ordinary SQL, and none of them can reach its tables.

use database_engine::sql::{
    SqlDatabase, SqlError, SqlLimits, SqlOutcome, SqlQueryAccess, SqlValue,
};
use database_engine::{
    BatchOperation, CheckpointStore, CollectionSchema, DocumentDatabase, IndexDefinition, Store,
};
use serde_json::json;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

const SQL_PREFIX: &[u8] = b"\0emda-sql-rows\x01";
const DOCUMENT_PREFIX: &[u8] = b"\0emda-document\x01";

type Keys = BTreeMap<Vec<u8>, Vec<u8>>;

/// An empty writable managed delta store.
fn managed(root: &Path) -> PathBuf {
    let path = root.join("store");
    let store = Store::open(&path).unwrap();
    store
        .write_batch(&[BatchOperation::Put {
            key: b"Kseed",
            value: b"seed",
        }])
        .unwrap();
    let digest = store.checkpoint_to(root.join("initial")).unwrap();
    drop(store);
    CheckpointStore::open(&path, root.join("initial"), &digest)
        .unwrap()
        .rollover_managed(root.join("managed"))
        .unwrap();
    path
}

fn open(path: &Path) -> CheckpointStore {
    CheckpointStore::open_managed_with_deltas(path).unwrap()
}

fn isolated(store: &CheckpointStore) -> SqlDatabase<'_> {
    SqlDatabase::with_isolated_checkpoint_store(store, SqlLimits::default()).unwrap()
}

fn public_sql(store: &CheckpointStore) -> SqlDatabase<'_> {
    SqlDatabase::new(DocumentDatabase::with_checkpoint_store(store))
}

fn all_keys(store: &CheckpointStore) -> Keys {
    let mut keys = Keys::new();
    let mut after: Option<Vec<u8>> = None;
    loop {
        let page = store.scan(after.as_deref(), None, 256).unwrap();
        let Some((last, _)) = page.last() else {
            return keys;
        };
        after = Some(last.clone());
        keys.extend(page);
    }
}

fn under(keys: &Keys, prefix: &[u8]) -> Keys {
    keys.iter()
        .filter(|(key, _)| key.starts_with(prefix))
        .map(|(key, value)| (key.clone(), value.clone()))
        .collect()
}

fn outside(keys: &Keys, prefix: &[u8]) -> Keys {
    keys.iter()
        .filter(|(key, _)| !key.starts_with(prefix))
        .map(|(key, value)| (key.clone(), value.clone()))
        .collect()
}

fn run(db: &SqlDatabase<'_>, sql: &str) -> SqlOutcome {
    db.execute(sql, &[])
        .unwrap_or_else(|error| panic!("{sql}: {error}"))
}

fn rows(db: &SqlDatabase<'_>, sql: &str) -> Vec<Vec<SqlValue>> {
    match run(db, sql) {
        SqlOutcome::Rows { rows, .. } => rows,
        other => panic!("{sql}: {other:?}"),
    }
}

fn int(n: i64) -> SqlValue {
    SqlValue::Integer(n)
}

fn text(s: &str) -> SqlValue {
    SqlValue::Text(s.into())
}

fn index(name: &str, field: &str, unique: bool) -> IndexDefinition {
    IndexDefinition {
        name: name.into(),
        fields: vec![vec![field.into()]],
        unique,
        partial: None,
    }
}

/// The IDs stored for `collection` under `prefix`.
fn stored_ids(keys: &Keys, prefix: &[u8], collection: &str) -> Vec<String> {
    let mut start = prefix.to_vec();
    start.push(b'D');
    start.extend_from_slice(&(collection.len() as u16).to_be_bytes());
    start.extend_from_slice(collection.as_bytes());
    keys.keys()
        .filter_map(|key| key.strip_prefix(start.as_slice()))
        .map(|id| String::from_utf8(id.to_vec()).unwrap())
        .collect()
}

/// Names that spell the isolated keys, used as public collection names.
const HOSTILE: [&str; 3] = [
    "\0emda-sql-rows\u{1}D\0\u{5}users",
    "\0emda-sql-rows\u{1}Tusers",
    "users\0emda-sql-rows\u{1}",
];

fn create_public_documents(store: &CheckpointStore) {
    let documents = DocumentDatabase::with_checkpoint_store(store);
    for name in ["users", "orders"].into_iter().chain(HOSTILE) {
        documents
            .create_collection(name, CollectionSchema::default())
            .unwrap();
    }
    documents
        .create_index("users", index("by_team", "team", false))
        .unwrap();
    documents
        .create_index("users", index("by_email", "email", true))
        .unwrap();
    documents
        .insert(
            "users",
            "public",
            &json!({"team": "red", "email": "a@x", "n": 1}),
        )
        .unwrap();
    documents
        .insert("orders", "public", &json!({"user_id": 1}))
        .unwrap();
    for name in HOSTILE {
        documents
            .insert(name, "Tusers", &json!({"hostile": true}))
            .unwrap();
    }
}

fn create_tables(db: &SqlDatabase<'_>) {
    for sql in [
        "CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT NOT NULL, team TEXT)",
        "CREATE UNIQUE INDEX by_email ON users (email)",
        "CREATE INDEX by_team ON users (team)",
        "CREATE TABLE orders (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id))",
        "CREATE TABLE notes (tenant TEXT, id INTEGER, body TEXT, PRIMARY KEY (tenant, id))",
        "INSERT INTO users (id, email, team) VALUES (1, 'a@x', 'red'), (2, 'b@x', 'blue'), (3, 'c@x', 'red')",
        "INSERT INTO orders (id, user_id) VALUES (10, 1), (11, 3)",
        "INSERT INTO notes (tenant, id, body) VALUES ('red', 1, 'r1'), ('blue', 1, 'b1'), ('red', 2, 'r2')",
    ] {
        run(db, sql);
    }
}

/// Reads through the table, the secondary index and the unique index, and
/// through the same predicates with index access disabled.
fn check_users(db: &SqlDatabase<'_>, red: &[i64]) {
    let expected: Vec<_> = red.iter().map(|id| vec![int(*id)]).collect();
    let by_team = "SELECT id FROM users WHERE team = 'red' ORDER BY id";
    assert_eq!(rows(db, by_team), expected);
    let scanned = db
        .transaction(|tx| tx.execute_force_full_scan_for_test(by_team, &[]))
        .unwrap();
    assert!(matches!(scanned, SqlOutcome::Rows { rows, .. } if rows == expected));
    assert!(db.recommend_index(by_team, &[]).unwrap().is_none());
    assert_eq!(
        rows(db, "SELECT team FROM users WHERE email = 'b@x'"),
        vec![vec![text("blue")]]
    );
}

#[test]
fn isolated_tables_never_touch_other_keys_in_a_shared_store() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = open(&path);

    // Raw keys, public documents and an ordinary SQL table, all using the
    // names the isolated tables will use.
    for key in ["Kusers", "K\0emda-sql-rows\u{1}Tusers", "users"] {
        store.put(key.as_bytes(), b"raw").unwrap();
    }
    create_public_documents(&store);
    let ordinary = public_sql(&store);
    run(
        &ordinary,
        "CREATE TABLE accounts (id INTEGER PRIMARY KEY, team TEXT)",
    );
    run(
        &ordinary,
        "INSERT INTO accounts (id, team) VALUES (1, 'ordinary')",
    );
    let before = all_keys(&store);
    assert!(under(&before, SQL_PREFIX).is_empty());

    let db = isolated(&store);
    create_tables(&db);
    check_users(&db, &[1, 3]);
    run(&db, "UPDATE users SET team = 'blue' WHERE id = 3");
    run(&db, "UPDATE users SET team = 'red' WHERE email = 'b@x'");
    run(&db, "UPDATE users SET team = 'blue' WHERE id = 2");
    run(&db, "DELETE FROM orders WHERE user_id = 3");
    run(&db, "DELETE FROM users WHERE id = 3");
    check_users(&db, &[1]);

    // Foreign keys are checked against the isolated parent only.
    assert!(matches!(
        db.execute("INSERT INTO orders (id, user_id) VALUES (12, 99)", &[]),
        Err(SqlError::Constraint(_))
    ));
    assert!(matches!(
        db.execute("DELETE FROM users WHERE id = 1", &[]),
        Err(SqlError::Constraint(_))
    ));
    assert_eq!(
        rows(
            &db,
            "SELECT users.email, orders.id FROM users JOIN orders ON users.id = orders.user_id"
        ),
        vec![vec![text("a@x"), int(10)]]
    );

    // Row filters for scoped reads and mutations stay inside the view.
    let deadline = Instant::now() + Duration::from_secs(30);
    let select = db.prepare("SELECT body FROM notes ORDER BY id").unwrap();
    let scoped = select
        .authorize_query(|_| SqlQueryAccess::TextEquals {
            column: "tenant",
            value: "red",
        })
        .unwrap();
    let outcome = db
        .execute_scoped_query_until(scoped, &[], deadline)
        .unwrap();
    assert!(
        matches!(outcome, SqlOutcome::Rows { rows, .. } if rows == [[text("r1")], [text("r2")]])
    );
    let delete = db.prepare("DELETE FROM notes WHERE id = 1").unwrap();
    let outcome = db
        .execute_filtered_mutation_until("notes", &delete, &[], deadline, "tenant", "red")
        .unwrap();
    assert!(matches!(outcome, SqlOutcome::Deleted { rows: 1 }));
    assert_eq!(
        rows(&db, "SELECT body FROM notes ORDER BY body"),
        vec![vec![text("b1")], vec![text("r2")]]
    );

    // Nothing that existed changed, and every new key is under the prefix.
    let after = all_keys(&store);
    assert_eq!(outside(&after, SQL_PREFIX), before);
    let isolated_keys = under(&after, SQL_PREFIX);
    for kind in *b"DMIUT" {
        assert!(
            isolated_keys
                .keys()
                .any(|key| key[SQL_PREFIX.len()] == kind),
            "no {} keys",
            char::from(kind)
        );
    }

    // Neither SQL catalog sees the other's tables.
    assert!(matches!(
        db.execute("SELECT * FROM accounts", &[]),
        Err(SqlError::NoSuchTable(_))
    ));
    assert!(matches!(
        ordinary.execute("SELECT * FROM users", &[]),
        Err(SqlError::NoSuchTable(_))
    ));

    // Public writes with the isolated rows' own IDs, then removal of the
    // same-named public collections and table, leave isolated data alone.
    let documents = db.document_database();
    let ids = stored_ids(&isolated_keys, SQL_PREFIX, "users");
    assert_eq!(ids.len(), 2);
    for id in &ids {
        assert_eq!(documents.get("users", id).unwrap(), None);
        documents
            .insert("users", id, &json!({"team": "red", "email": id}))
            .unwrap();
    }
    assert_eq!(under(&all_keys(&store), SQL_PREFIX), isolated_keys);
    documents.verify_collection("users").unwrap();
    // Reads ignore the public documents that now share the rows' IDs.
    check_users(&db, &[1]);
    for name in ["users", "orders"].into_iter().chain(HOSTILE) {
        documents.drop_collection(name).unwrap();
    }
    run(
        &ordinary,
        "CREATE TABLE users (id INTEGER PRIMARY KEY, other TEXT)",
    );
    run(&ordinary, "DROP TABLE users");
    assert_eq!(under(&all_keys(&store), SQL_PREFIX), isolated_keys);
    check_users(&db, &[1]);

    // A public document transaction cannot use raw keys to reach the view.
    let documents = DocumentDatabase::with_checkpoint_store(&store);
    for key in isolated_keys.keys() {
        for denied in [
            documents.transaction(|tx| tx.get_raw(key).map(drop)),
            documents.transaction(|tx| tx.put_raw(key, b"x")),
            documents.transaction(|tx| tx.delete_raw(key)),
        ] {
            assert_eq!(denied.unwrap_err().kind(), std::io::ErrorKind::InvalidInput);
        }
    }
    assert_eq!(under(&all_keys(&store), SQL_PREFIX), isolated_keys);

    // Dropping isolated tables removes only isolated keys.
    create_public_documents(&store);
    let public = outside(&all_keys(&store), SQL_PREFIX);
    assert!(!under(&public, DOCUMENT_PREFIX).is_empty());
    for table in ["notes", "orders", "users"] {
        run(&db, &format!("DROP TABLE {table}"));
    }
    let end = all_keys(&store);
    assert_eq!(under(&end, SQL_PREFIX), Keys::new());
    assert_eq!(end, public);
}

#[test]
fn isolated_tables_survive_delta_publication_fold_and_reopen() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    {
        let store = open(&path);
        create_public_documents(&store);
        create_tables(&isolated(&store));
        store.publish_delta().unwrap();
        let db = isolated(&store);
        run(&db, "UPDATE users SET team = 'blue' WHERE id = 3");
        run(&db, "DELETE FROM notes WHERE tenant = 'blue'");
        store.publish_delta().unwrap();
        // This change stays in the log suffix.
        run(&db, "INSERT INTO orders (id, user_id) VALUES (12, 2)");
    }
    for round in 0..3 {
        let store = open(&path);
        let db = isolated(&store);
        check_users(&db, &[1]);
        assert_eq!(
            rows(&db, "SELECT id FROM orders ORDER BY id"),
            vec![vec![int(10)], vec![int(11)], vec![int(12)]]
        );
        assert_eq!(
            rows(&db, "SELECT body FROM notes ORDER BY body"),
            vec![vec![text("r1")], vec![text("r2")]]
        );
        assert!(matches!(
            db.execute("DELETE FROM users WHERE id = 2", &[]),
            Err(SqlError::Constraint(_))
        ));
        assert!(matches!(
            db.execute(
                "INSERT INTO users (id, email, team) VALUES (4, 'a@x', 'red')",
                &[]
            ),
            Err(SqlError::Constraint(_))
        ));
        let documents = db.document_database();
        assert_eq!(
            documents.get("users", "public").unwrap().unwrap()["n"],
            json!(1)
        );
        documents.verify_collection("users").unwrap();
        // The reopened view accepts writes.
        let id = 20 + round;
        run(
            &db,
            &format!("INSERT INTO users (id, email, team) VALUES ({id}, '{id}@x', 'green')"),
        );
        run(&db, &format!("DELETE FROM users WHERE id = {id}"));
        if round == 0 {
            store.publish_delta().unwrap();
            store.fold_deltas_into_base().unwrap();
        }
    }
}

#[test]
fn filtered_aggregates_rebind_each_scope_and_recheck_the_current_column() {
    fn check(db: SqlDatabase<'_>) {
        run(
            &db,
            "CREATE TABLE sales (id INTEGER PRIMARY KEY, tenant TEXT, amount INTEGER)",
        );
        run(
            &db,
            "INSERT INTO sales VALUES (1,'red',4),(2,'blue',7),(3,'red',8),(4,NULL,100)",
        );
        let stmt = db
            .prepare("SELECT COUNT(*), SUM(amount) FROM sales WHERE amount > ?")
            .unwrap();
        let deadline = Instant::now() + Duration::from_secs(10);
        let read = |value: &str| {
            let scoped = stmt
                .authorize_query(|_| SqlQueryAccess::TextEquals {
                    column: "tenant",
                    value,
                })
                .unwrap();
            db.execute_scoped_query_until(scoped, &[int(0)], deadline)
        };
        for (tenant, count, sum) in [
            ("red", 2, int(12)),
            ("blue", 1, int(7)),
            ("absent", 0, SqlValue::Null),
            ("red", 2, int(12)),
        ] {
            let result = read(tenant).unwrap();
            assert!(matches!(result, SqlOutcome::Rows { rows, .. } if rows == [[int(count), sum]]));
        }
        // A prepared statement must not retain either a predicate or its former column type.
        let unrestricted = stmt.authorize_query(|_| SqlQueryAccess::AllRows).unwrap();
        let all = db
            .execute_scoped_query_until(unrestricted, &[int(0)], deadline)
            .unwrap();
        assert!(matches!(all, SqlOutcome::Rows { rows, .. } if rows == [[int(4), int(119)]]));
        run(&db, "ALTER TABLE sales RENAME COLUMN tenant TO owner");
        run(&db, "ALTER TABLE sales ADD COLUMN tenant INTEGER");
        assert!(
            matches!(read("red"), Err(SqlError::Io(e)) if e.kind() == std::io::ErrorKind::PermissionDenied)
        );
    }
    let root = tempfile::tempdir().unwrap();
    let ordinary = Store::open(root.path().join("ordinary")).unwrap();
    check(SqlDatabase::new(DocumentDatabase::new(&ordinary)));
    let economy = open(&managed(root.path()));
    check(isolated(&economy));
}
