//! V3 stores shared by the fixture generator and the compatibility test. Uses
//! only APIs present in v0.9.0. `ordinary` holds the mixed-v09 workload.
//! `economy` holds a smaller one, spread over the base, the run and the tail.
use crate::workload;
use database_engine::{
    CheckpointStore, CollectionSchema, DocumentDatabase, IndexDefinition, SqlDatabase, SqlError,
    SqlLimits, SqlOutcome, SqlValue, Store,
};
use rustix::fs::{XattrFlags, getxattr, setxattr};
use serde_json::json;
use std::fs;
use std::path::Path;

pub const XATTR: &str = "user.db.commit.v3";

pub fn witness(store: &Path) -> Vec<u8> {
    let mut bytes = [0; 64];
    let size = getxattr(store.join("records.log"), XATTR, &mut bytes[..]).unwrap();
    bytes[..size].to_vec()
}

/// Writes the log, the identity anchor and the boundary kept in an xattr.
pub fn install(store: &Path, [log, state, witness]: [&[u8]; 3]) {
    fs::create_dir(store).unwrap();
    let path = store.join("records.log");
    fs::write(&path, log).unwrap();
    fs::write(store.join("commit.state"), state).unwrap();
    // Every released store directory holds this empty file. Managed opens need it.
    fs::write(store.join("store.lock"), []).unwrap();
    setxattr(&path, XATTR, witness, XattrFlags::CREATE).unwrap();
}

fn run(sql: &SqlDatabase<'_>, statement: &str) -> SqlOutcome {
    sql.execute(statement, &[])
        .unwrap_or_else(|error| panic!("{statement}: {error}"))
}

fn isolated(store: &CheckpointStore) -> SqlDatabase<'_> {
    SqlDatabase::with_isolated_checkpoint_store(store, SqlLimits::default()).unwrap()
}

// Inline values require the reclaim reserve, as in the server's economy mode.
fn configure(store: &CheckpointStore) {
    store.set_delta_quota(Some(16 << 20)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    store.set_delta_reclaim_reserve_options(true, true).unwrap();
    store.set_delta_inline_values(true).unwrap();
}

/// Fills `ordinary` and `economy`, both copies of one empty V3 store.
pub fn fill(root: &Path) {
    workload::fill_ordinary(&Store::open(root.join("ordinary")).unwrap());

    let economy = root.join("economy");
    let store = Store::open(&economy).unwrap();
    store.put(b"k", b"first").unwrap();
    let digest = store.checkpoint_to(root.join("seed")).unwrap();
    drop(store);
    CheckpointStore::open(&economy, root.join("seed"), &digest)
        .unwrap()
        .rollover_managed(root.join("managed"))
        .unwrap();
    let store = CheckpointStore::open_managed_with_deltas(&economy).unwrap();
    configure(&store);
    let (docs, sql) = (
        DocumentDatabase::with_checkpoint_store(&store),
        isolated(&store),
    );
    // Base
    docs.create_collection("notes", CollectionSchema::default())
        .unwrap();
    let index = IndexDefinition {
        name: "slug".into(),
        fields: vec![vec!["slug".into()]],
        unique: true,
        partial: None,
    };
    docs.create_index("notes", index).unwrap();
    docs.insert("notes", "a", &json!({"slug": "one", "n": 1}))
        .unwrap();
    docs.insert("notes", "gone", &json!({"slug": "gone"}))
        .unwrap();
    run(
        &sql,
        "CREATE TABLE item (id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, score REAL)",
    );
    run(
        &sql,
        "INSERT INTO item VALUES (1, 'é🐈', -0.1), (2, 'two', NULL), (3, 'gone', 0.0)",
    );
    store.publish_delta().unwrap();
    store.fold_deltas_into_base().unwrap();
    // Run
    docs.replace("notes", "a", &json!({"slug": "one", "n": 2}), false)
        .unwrap();
    assert!(docs.delete("notes", "gone").unwrap());
    run(&sql, "DELETE FROM item WHERE id = 3");
    store.publish_delta().unwrap();
    // Tail
    docs.insert("notes", "b", &json!({"slug": "two", "n": null}))
        .unwrap();
    run(&sql, "UPDATE item SET score = 2.5 WHERE id = 2");
    store.put(b"k", &[0, 255]).unwrap();
}

/// Reads every value and tries edits that constraints must refuse.
pub fn check(root: &Path, advanced: bool) {
    workload::check_ordinary(&Store::open(root.join("ordinary")).unwrap(), advanced);
    let store = CheckpointStore::open_managed_with_deltas(root.join("economy")).unwrap();
    check_economy(&store, advanced);
}

fn check_economy(store: &CheckpointStore, advanced: bool) {
    let value: &[u8] = if advanced { b"advanced" } else { &[0, 255] };
    assert_eq!(store.get(b"k").unwrap().as_deref(), Some(value));
    let docs = DocumentDatabase::with_checkpoint_store(store);
    let new = advanced.then(|| json!({"slug": "three"}));
    for (id, expected) in [
        ("a", Some(json!({"slug": "one", "n": 2}))),
        ("b", Some(json!({"slug": "two", "n": null}))),
        ("gone", None),
        ("c", new),
    ] {
        assert_eq!(docs.get("notes", id).unwrap(), expected, "{id}");
    }
    let stats = docs.verify_collection("notes").unwrap();
    let count = if advanced { 3 } else { 2 };
    assert_eq!((stats.documents, stats.index_keys), (count, 2 * count));
    assert!(docs.insert("notes", "x", &json!({"slug": "two"})).is_err());

    let sql = isolated(store);
    let row = |id, name: &str, score| {
        vec![
            SqlValue::Integer(id),
            SqlValue::Text(name.into()),
            SqlValue::Real(score),
        ]
    };
    let mut rows = vec![row(1, "é🐈", -0.1), row(2, "two", 2.5)];
    if advanced {
        rows.push(row(4, "new", 1.0));
    }
    assert_eq!(
        run(&sql, "SELECT * FROM item ORDER BY id"),
        SqlOutcome::Rows {
            columns: ["id", "name", "score"].map(Into::into).to_vec(),
            rows,
        }
    );
    let duplicate = sql.execute("INSERT INTO item VALUES (9, 'two', 0.0)", &[]);
    assert!(
        matches!(duplicate, Err(SqlError::Constraint(_))),
        "{duplicate:?}"
    );
}

/// Edits both stores and publishes a run. `reclaim` also replaces the economy
/// log, which must install a new boundary with it.
pub fn advance(root: &Path, reclaim: bool) {
    workload::advance_ordinary(&Store::open(root.join("ordinary")).unwrap());
    let store = CheckpointStore::open_managed_with_deltas(root.join("economy")).unwrap();
    configure(&store);
    DocumentDatabase::with_checkpoint_store(&store)
        .insert("notes", "c", &json!({"slug": "three"}))
        .unwrap();
    run(&isolated(&store), "INSERT INTO item VALUES (4, 'new', 1.0)");
    store.publish_delta().unwrap();
    store.put(b"k", b"advanced").unwrap();
    if reclaim {
        let (store, _) = store
            .reclaim_delta(&root.join("economy.reclaim"), 0)
            .map_err(|(_, error)| error)
            .unwrap();
        check_economy(&store, true);
    }
}
