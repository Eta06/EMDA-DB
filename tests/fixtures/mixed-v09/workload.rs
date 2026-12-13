//! One workload shared by the fixture generator and the compatibility test.
//! Uses only APIs present in v0.9.0, so either revision can write or read it.
use database_engine::{
    BatchOperation, CheckpointStore, CollectionSchema, DocumentDatabase, DocumentFilter,
    DocumentQuery, DocumentQueryAccess, FieldRule, FieldType, IndexDefinition, IndexValue,
    PartialFilter, SqlDatabase, SqlError, SqlLimits, SqlOutcome, SqlValue, Store,
};
use serde_json::{Value, json};
use std::fs;
use std::path::{Path, PathBuf};

const EMPTY_LOG: &[u8] = include_bytes!("../v2-empty-records.log");
const EMPTY_STATE: &[u8] = include_bytes!("../v2-empty-commit.state");

type Rows = Vec<(Vec<u8>, Vec<u8>)>;

fn path(name: &str) -> Vec<String> {
    name.split('.').map(Into::into).collect()
}

fn index(name: &str, fields: &[&str], unique: bool) -> IndexDefinition {
    IndexDefinition {
        name: name.into(),
        fields: fields.iter().map(|field| path(field)).collect(),
        unique,
        partial: None,
    }
}

fn run(sql: &SqlDatabase<'_>, statement: &str, params: &[SqlValue]) -> SqlOutcome {
    sql.execute(statement, params)
        .unwrap_or_else(|error| panic!("{statement}: {error}"))
}

fn text(value: &str) -> SqlValue {
    SqlValue::Text(value.into())
}

fn ada(level: i64) -> Value {
    json!({"email": "ada@example.test", "level": level, "team": "core",
           "profile": {"tags": ["x", "é🐈"], "ratio": -1.25e-3, "max": u64::MAX}})
}

fn bo() -> Value {
    json!({"email": "bo@example.test", "level": 0, "team": null})
}

/// Schema rules, every index kind, typed SQL rows and constraints.
fn populate(docs: &DocumentDatabase<'_>, sql: &SqlDatabase<'_>) {
    let rule = |name, field_type, required, nullable| FieldRule {
        path: path(name),
        field_type,
        required,
        nullable,
    };
    let schema = CollectionSchema {
        fields: vec![
            rule(
                "email",
                FieldType::StringBytes { min: 3, max: 40 },
                true,
                false,
            ),
            rule(
                "level",
                FieldType::IntegerRange { min: 0, max: 9 },
                true,
                false,
            ),
            rule("team", FieldType::String, false, true),
            rule("profile.tags", FieldType::Array, false, false),
        ],
    };
    docs.create_collection("people", schema).unwrap();
    docs.create_index("people", index("email", &["email"], true))
        .unwrap();
    docs.create_index("people", index("team_level", &["team", "level"], false))
        .unwrap();
    let mut partial = index("core", &["level"], false);
    partial.partial = Some(PartialFilter::Equals {
        path: path("team"),
        value: IndexValue::String("core".into()),
    });
    docs.create_index("people", partial).unwrap();
    docs.insert("people", "ada", &ada(1)).unwrap();
    docs.insert("people", "bo", &bo()).unwrap();
    docs.insert("people", "gone", &json!({"email": "gone", "level": 2}))
        .unwrap();

    run(
        sql,
        "CREATE TABLE team (id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL)",
        &[],
    );
    run(
        sql,
        "CREATE TABLE member (id INTEGER PRIMARY KEY, \
         team INTEGER REFERENCES team(id) ON DELETE CASCADE, name VARCHAR(16) NOT NULL, \
         score REAL, active BOOLEAN DEFAULT TRUE, level INTEGER DEFAULT 1 CHECK (level >= 0))",
        &[],
    );
    run(sql, "CREATE INDEX member_team ON member (team, level)", &[]);
    run(sql, "INSERT INTO team VALUES (1, 'core'), (2, 'old')", &[]);
    run(
        sql,
        "INSERT INTO member (id, team, name, score) VALUES (?, ?, ?, ?)",
        &[
            SqlValue::Integer(i64::MIN),
            SqlValue::Integer(1),
            text("é🐈"),
            SqlValue::Real(-0.1),
        ],
    );
    run(
        sql,
        "INSERT INTO member VALUES (2, 1, 'bo', NULL, FALSE, 3), (3, 2, 'gone', 2.5, NULL, 0)",
        &[],
    );
}

/// Edits, deletions, catalog migrations and an index build left unfinished.
fn revise(docs: &DocumentDatabase<'_>, sql: &SqlDatabase<'_>) {
    docs.replace("people", "ada", &ada(7), false).unwrap();
    assert!(docs.delete("people", "gone").unwrap());
    docs.create_collection("queue", CollectionSchema::default())
        .unwrap();
    for id in ["a", "b", "c"] {
        docs.insert("queue", id, &json!({"n": id.as_bytes()[0]}))
            .unwrap();
    }
    docs.start_index_build("queue", index("n", &["n"], true))
        .unwrap();
    assert_eq!(
        docs.advance_index_build("queue", "n", 1).unwrap().processed,
        1
    );

    run(sql, "ALTER TABLE member ADD COLUMN note TEXT", &[]);
    run(sql, "ALTER TABLE member RENAME COLUMN score TO points", &[]);
    run(
        sql,
        "UPDATE member SET note = ?, level = 5 WHERE id = 2",
        &[text("it's")],
    );
    assert_eq!(
        run(sql, "DELETE FROM team WHERE id = 2", &[]),
        SqlOutcome::Deleted { rows: 1 }
    );
}

fn new_v2(store: &Path) {
    fs::create_dir(store).unwrap();
    fs::write(store.join("records.log"), EMPTY_LOG).unwrap();
    fs::write(store.join("commit.state"), EMPTY_STATE).unwrap();
}

/// Creates `ordinary` and `economy` under an existing, empty absolute path.
/// Starting from one empty V2 store fixes the log identity, so equal code
/// produces equal log, base and run bytes on every platform.
pub fn write(root: &Path) {
    let ordinary = root.join("ordinary");
    new_v2(&ordinary);
    let store = Store::open(&ordinary).unwrap();
    fill_ordinary(&store);
    drop(store);

    let economy = root.join("economy");
    new_v2(&economy);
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
    let docs = DocumentDatabase::with_checkpoint_store(&store);
    let sql = isolated(&store);
    populate(&docs, &sql);
    store.publish_delta().unwrap();
    store.fold_deltas_into_base().unwrap();
    revise(&docs, &sql);
    store.publish_delta().unwrap();
    store.write_batch(&final_kv()).unwrap();
    drop((docs, sql));
    drop(store);
}

// Inline values require the reclaim reserve, as in the server's economy mode.
fn configure(store: &CheckpointStore) {
    store.set_delta_quota(Some(16 << 20)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    store.set_delta_reclaim_reserve_options(true, true).unwrap();
    store.set_delta_inline_values(true).unwrap();
}

pub fn fill_ordinary(store: &Store) {
    let sql = SqlDatabase::new(DocumentDatabase::new(store));
    populate(sql.document_database(), &sql);
    revise(sql.document_database(), &sql);
    store.put(b"k", b"first").unwrap();
    store.write_batch(&final_kv()).unwrap();
}

fn final_kv() -> [BatchOperation<'static>; 3] {
    [
        BatchOperation::Put {
            key: b"k",
            value: &[0, 255],
        },
        BatchOperation::Put {
            key: b"z",
            value: b"",
        },
        BatchOperation::Delete { key: b"missing" },
    ]
}

fn isolated(store: &CheckpointStore) -> SqlDatabase<'_> {
    SqlDatabase::with_isolated_checkpoint_store(store, SqlLimits::default()).unwrap()
}

fn rejected(result: Result<SqlOutcome, SqlError>) {
    assert!(matches!(result, Err(SqlError::Constraint(_))), "{result:?}");
}

fn check_views(docs: &DocumentDatabase<'_>, sql: &SqlDatabase<'_>, advanced: bool) {
    assert_eq!(docs.get("people", "ada").unwrap(), Some(ada(7)));
    assert_eq!(docs.get("people", "bo").unwrap(), Some(bo()));
    assert_eq!(docs.get("people", "gone").unwrap(), None);
    let names: Vec<_> = docs.indexes("people").unwrap();
    assert_eq!(names.len(), 3, "{names:?}");
    let page = docs
        .query_planned(
            "people",
            &DocumentQuery {
                filter: DocumentFilter::Equal {
                    path: path("email"),
                    value: json!("bo@example.test"),
                },
                ..Default::default()
            },
        )
        .unwrap();
    assert!(
        !matches!(page.access, DocumentQueryAccess::CollectionScan),
        "{:?}",
        page.access
    );
    assert_eq!(page.result.documents.len(), 1);
    assert_eq!(page.result.documents[0].id, "bo");
    let people = docs.verify_collection("people").unwrap();
    // A unique index holds two keys per document. Only ada is in `core`.
    let count = if advanced { 3 } else { 2 };
    assert_eq!(
        (people.documents, people.index_keys),
        (count, 3 * count + 1)
    );
    // The unique index and schema rules still bind.
    for invalid in [
        json!({"email": "ada@example.test", "level": 1}),
        json!({"email": "new@example.test", "level": 10}),
        json!({"email": "é", "level": 1}),
    ] {
        assert!(docs.insert("people", "x", &invalid).is_err(), "{invalid}");
    }
    let jobs = docs.index_jobs("queue").unwrap();
    if advanced {
        assert!(jobs.is_empty());
        let queue = docs.verify_collection("queue").unwrap();
        assert_eq!((queue.documents, queue.index_keys), (3, 6));
    } else {
        assert_eq!(jobs.len(), 1);
    }

    let int = SqlValue::Integer;
    let mut rows = vec![
        vec![
            int(i64::MIN),
            int(1),
            text("é🐈"),
            SqlValue::Real(-0.1),
            SqlValue::Boolean(true),
            int(1),
            SqlValue::Null,
        ],
        vec![
            int(2),
            int(1),
            text("bo"),
            SqlValue::Null,
            SqlValue::Boolean(false),
            int(5),
            text("it's"),
        ],
    ];
    if advanced {
        let mut row = vec![int(4), int(1), text("new"), SqlValue::Real(1.0)];
        row.extend([SqlValue::Boolean(true), int(1), text("later")]);
        rows.push(row);
    }
    let columns = ["id", "team", "name", "points", "active", "level", "note"];
    assert_eq!(
        run(sql, "SELECT * FROM member ORDER BY id", &[]),
        SqlOutcome::Rows {
            columns: columns.map(Into::into).to_vec(),
            rows,
        }
    );
    assert_eq!(
        run(
            sql,
            "SELECT id FROM member WHERE team = 1 AND level = 5",
            &[]
        ),
        SqlOutcome::Rows {
            columns: vec!["id".into()],
            rows: vec![vec![int(2)]],
        }
    );
    for statement in [
        "INSERT INTO team VALUES (9, 'core')",
        "INSERT INTO member (id, team, name) VALUES (9, 2, 'orphan')",
        "INSERT INTO member (id, team, name, level) VALUES (9, 1, 'low', -1)",
        "INSERT INTO member (id, team, name) VALUES (9, 1, NULL)",
        "INSERT INTO member (id, team, name) VALUES (9, 1, 'seventeen letters')",
    ] {
        rejected(sql.execute(statement, &[]));
    }
}

fn advance_views(docs: &DocumentDatabase<'_>, sql: &SqlDatabase<'_>) {
    while !docs.advance_index_build("queue", "n", 1).unwrap().complete {}
    docs.insert(
        "people",
        "cy",
        &json!({"email": "cy@example.test", "level": 9, "team": "ops"}),
    )
    .unwrap();
    run(
        sql,
        "INSERT INTO member (id, team, name, points, note) VALUES (4, 1, 'new', 1.0, 'later')",
        &[],
    );
}

fn kv(advanced: bool) -> Rows {
    let mut rows = vec![(b"k".to_vec(), vec![0, 255]), (b"z".to_vec(), vec![])];
    if advanced {
        rows[0].1 = b"advanced".to_vec();
    }
    rows
}

pub fn check_ordinary(store: &Store, advanced: bool) {
    assert_eq!(store.scan(Some(b"a"), None, 10).unwrap(), kv(advanced));
    let sql = SqlDatabase::new(DocumentDatabase::new(store));
    check_views(sql.document_database(), &sql, advanced);
}

pub fn check_economy(store: &CheckpointStore, advanced: bool) {
    assert_eq!(store.scan(Some(b"a"), None, 10).unwrap(), kv(advanced));
    let docs = DocumentDatabase::with_checkpoint_store(store);
    // Isolated tables are not public collections.
    assert!(docs.get("member", "2").is_err());
    check_views(&docs, &isolated(store), advanced);
}

/// Opens both stores and checks every visible value and constraint.
pub fn check(root: &Path, advanced: bool) {
    check_ordinary(&Store::open(root.join("ordinary")).unwrap(), advanced);
    let economy = CheckpointStore::open_managed_with_deltas(root.join("economy")).unwrap();
    check_economy(&economy, advanced);
}

pub fn advance_ordinary(store: &Store) {
    let sql = SqlDatabase::new(DocumentDatabase::new(store));
    advance_views(sql.document_database(), &sql);
    store.put(b"k", b"advanced").unwrap();
}

/// Finishes the index build, adds rows and publishes a run. `reclaim` also
/// replaces the economy log.
pub fn advance(root: &Path, reclaim: bool) {
    advance_ordinary(&Store::open(root.join("ordinary")).unwrap());
    let path: PathBuf = root.join("economy");
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    configure(&store);
    advance_views(
        &DocumentDatabase::with_checkpoint_store(&store),
        &isolated(&store),
    );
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
