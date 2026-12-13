//! Documents on economy data (`economy_documents`), driven through
//! authenticated `Project::execute` on projects opened from a configuration.
use super::*;

const PROJECT: &str = "free";
// Credential ids double as the index of their token byte.
const CREDENTIALS: [&str; 9] = [
    "owner",
    "writer",
    "reader",
    "notes-writer",
    "notes-reader",
    "notes-write-only",
    "kv-admin",
    "nested",
    "tenant",
];

struct Server {
    hosted: HostedProjects,
}

impl Server {
    fn open(root: &Path, extra: Value) -> io::Result<Self> {
        let credential = |id: &str| {
            let secret = CREDENTIALS.iter().position(|name| *name == id).unwrap() as u8 + 1;
            let role = match id {
                "owner" | "kv-admin" => "admin",
                "reader" => "read",
                "notes-reader" => "read",
                _ => "write",
            };
            let mut value = json!({
                "id": id,
                "token_sha256": protocol::hex(&Sha256::digest([secret; 32])),
                "role": role,
                "expires_unix_seconds": u64::MAX,
            });
            match id {
                "tenant" => {
                    value["scope"] = json!({
                        "sql_tables": {"notes":"write"},
                        "sql_row_filters": {"notes":{"column":"tenant","equals":"red","allow_writes":true}}
                    });
                }
                "notes-writer" => {
                    value["scope"] = json!({"document_collections": {"notes": "write"}});
                }
                "notes-reader" => {
                    value["scope"] = json!({"document_collections": {"notes": "read"}});
                }
                "notes-write-only" => {
                    value["scope"] = json!({"document_collections": {"notes": "write_only"}});
                }
                "nested" => {
                    value["scope"] = json!({"kv_prefixes": {"k": "read", "k/secret": "write_only"}})
                }
                "kv-admin" => value["scope"] = json!({"kv_prefixes": {"k": "write"}}),
                _ => {}
            }
            value
        };
        let mut project = json!({
            "id": PROJECT,
            "max_in_flight": 4,
            "data_log_bytes": 4096,
            "sql_log_bytes": 4096,
            "max_live_keys_per_store": 128,
            "credentials": CREDENTIALS.map(credential),
        });
        for (key, value) in extra.as_object().unwrap() {
            project[key] = value.clone();
        }
        let config: Config = serde_json::from_value(json!({
            "bind": "127.0.0.1:0",
            "data_root": root,
            "tls_cert": "",
            "tls_key": "",
            "max_connections": 8,
            "timeout_ms": 10_000,
            "projects": [project],
        }))?;
        let hosted = config
            .open_projects(false)
            .map_err(|error| io::Error::other(error.to_string()))?;
        Ok(Self { hosted })
    }

    fn documents(root: &Path, quota: u64) -> Self {
        Self::open(
            root,
            json!({"economy_data_bytes": quota, "economy_documents": true}),
        )
        .unwrap()
    }

    fn run_until(
        &self,
        credential: &str,
        operation: Operation,
        deadline: Instant,
    ) -> Result<Value, Failure> {
        let secret = CREDENTIALS
            .iter()
            .position(|name| *name == credential)
            .unwrap() as u8
            + 1;
        self.hosted.projects[PROJECT].execute(
            Request {
                version: protocol::VERSION,
                project: PROJECT.into(),
                credential: credential.into(),
                token: protocol::hex(&[secret; 32]),
                kv_layout: None,
                operation,
            },
            deadline,
        )
    }

    fn run(&self, credential: &str, operation: Operation) -> Result<Value, Failure> {
        self.run_until(
            credential,
            operation,
            Instant::now() + Duration::from_secs(10),
        )
    }

    fn owner(&self, operation: Operation) -> Result<Value, Failure> {
        self.run("owner", operation)
    }

    fn used_bytes(&self) -> u64 {
        self.owner(Operation::ProjectUsage).unwrap()["economy_data"]["used_bytes"]
            .as_u64()
            .unwrap()
    }

    fn reclaim(&self) -> Value {
        let _serial = RECLAIM_SERIAL.lock();
        self.owner(Operation::EconomyReclaim { grant_bytes: 0 })
            .unwrap()
    }
}

fn root() -> tempfile::TempDir {
    let directory = tempfile::tempdir().unwrap();
    fs::set_permissions(directory.path(), fs::Permissions::from_mode(0o700)).unwrap();
    directory
}

#[test]
fn compatibility_matrix_rejects_incompatible_profiles_and_out_of_range_limits() {
    // Defer opening storage so refusal is attributable to configuration,
    // not to a missing packed base, a prior store identity or a write limit.
    let keys = root();
    let key = keys.path().join("key");
    fs::write(&key, [7_u8; 32]).unwrap();
    fs::set_permissions(&key, fs::Permissions::from_mode(0o600)).unwrap();
    let packed = json!({"table":"events", "key_file":key});
    let shard = json!({"layout":"fixed", "index":0, "count":2});
    let accepts = |mut config: Value| {
        let directory = root();
        config["idle_timeout_ms"] = json!(1000);
        Server::open(directory.path(), config).is_ok()
    };
    assert_eq!(
        accepts(json!({"packed_sql":packed})),
        cfg!(feature = "packed-sql")
    );
    for valid in [
        json!({"store_key_file":key}),
        json!({"kv_shard":shard, "max_live_keys_per_store":2}),
        json!({"max_live_keys_per_store":1}),
        json!({"max_live_keys_per_store":1_000_000}),
        json!({"economy_data_bytes":1 << 20, "economy_sql":true}),
    ] {
        assert!(accepts(valid.clone()), "rejected {valid}");
    }
    for invalid in [
        json!({"packed_sql":packed, "store_key_file":key}),
        json!({"packed_sql":packed, "kv_shard":shard}),
        json!({"packed_sql":packed, "economy_data_bytes":1 << 20}),
        json!({"store_key_file":key, "economy_data_bytes":1 << 20}),
        json!({"kv_shard":shard, "economy_data_bytes":1 << 20}),
        json!({"kv_shard":shard, "max_live_keys_per_store":1}),
        json!({"max_live_keys_per_store":0}),
        json!({"max_live_keys_per_store":1_000_001}),
        json!({"data_log_bytes":4095}),
        json!({"sql_log_bytes":4095}),
        json!({"economy_data_bytes":(1 << 20) - 1}),
        json!({"economy_sql":true}),
    ] {
        assert!(!accepts(invalid.clone()), "accepted {invalid}");
    }
}

#[test]
fn compatibility_matrix_fixed_shard_allows_only_point_kv_data_requests() {
    let directory = root();
    let shard = KvShard {
        layout: "fixed".into(),
        index: 0,
        count: 2,
    };
    let server = Server::open(directory.path(), json!({"kv_shard":shard})).unwrap();
    let key = (0..100)
        .map(|i| format!("key-{i}"))
        .find(|key| shard.contains(key))
        .unwrap();
    // Bypass ShardedKv's local checks. Supply the correct layout and owner
    // credential so wrong-shard and authorization errors cannot mask a bug.
    let run = |operation| {
        server.hosted.projects[PROJECT].execute(
            Request {
                version: protocol::VERSION,
                project: PROJECT.into(),
                credential: CREDENTIALS[0].into(),
                token: protocol::hex(&[1; 32]),
                kv_layout: Some(shard.layout.clone()),
                operation,
            },
            Instant::now() + Duration::from_secs(10),
        )
    };
    assert_eq!(run(kv_put(&key, "01")), Ok(Value::Null));
    let digest = protocol::hex(&Sha256::digest([1_u8]));
    for operation in [
        Operation::KvKeys {
            prefix: String::new(),
            after: None,
            limit: 1,
        },
        Operation::KvComparePut {
            key: key.clone(),
            expected_sha256: digest.clone(),
            value_hex: "02".into(),
        },
        Operation::KvCompareDelete {
            key: key.clone(),
            expected_sha256: digest,
        },
        create("notes"),
        get("notes", "1"),
        insert("notes", "1", note("a")),
        replace("notes", "1", note("b")),
        delete("notes", "1"),
        sql(false),
        sql(true),
    ] {
        assert_eq!(run(operation), Err(Failure::InvalidOperation));
    }
    assert_eq!(run(kv_get(&key)), Ok(json!("01")));
    assert_eq!(
        run(Operation::KvDelete { key: key.clone() }),
        Ok(Value::Null)
    );
    assert_eq!(run(kv_get(&key)), Ok(Value::Null));
}

#[test]
fn ordinary_live_key_bytes_cover_encoded_keys_on_write_and_reopen() {
    let directory = root();
    let open = |bytes: usize| {
        Server::open(
            directory.path(),
            json!({
                "max_live_key_bytes_per_store": bytes,
            }),
        )
    };
    assert!(open(0).is_err());
    assert!(open((64 << 20) + 1).is_err());
    assert!(
        Server::open(
            directory.path(),
            json!({
                "max_live_key_bytes_per_store": 1024,
                "economy_data_bytes": 64 << 20,
            })
        )
        .is_err()
    );
    let server = open(5).unwrap();
    // Each KV key carries one namespace byte. é adds two UTF-8 bytes.
    server.owner(kv_put("é", "01")).unwrap();
    server.owner(kv_put("a", "02")).unwrap();
    server.owner(kv_put("a", "03")).unwrap();
    assert_eq!(server.owner(kv_put("b", "04")), Err(Failure::Limit));
    assert_eq!(server.owner(kv_get("b")), Ok(Value::Null));
    drop(server);
    assert!(open(4).is_err());
    let server = open(5).unwrap();
    assert_eq!(server.owner(kv_get("a")), Ok(json!("03")));
    assert_eq!(server.owner(kv_get("é")), Ok(json!("01")));
    server
        .owner(Operation::KvDelete { key: "a".into() })
        .unwrap();
    server.owner(kv_put("b", "04")).unwrap();
    drop(server);
    let server = open(64 << 20).unwrap();
    assert_eq!(server.owner(kv_get("b")), Ok(json!("04")));
    assert_eq!(server.owner(kv_get("a")), Ok(Value::Null));
}

#[test]
fn economy_block_cache_limit_is_bounded_and_survives_reclaim_and_reopen() {
    let directory = root();
    let open = |limit: usize| {
        Server::open(
            directory.path(),
            json!({
                "economy_data_bytes": 64 << 20,
                "economy_block_cache_bytes": limit,
            }),
        )
    };
    assert!(Server::open(directory.path(), json!({"economy_block_cache_bytes": 0})).is_err());
    assert!(open(DEFAULT_CHECKPOINT_BLOCK_CACHE_BYTES + 1).is_err());
    for limit in [0, 64 << 10, DEFAULT_CHECKPOINT_BLOCK_CACHE_BYTES] {
        let server = open(limit).unwrap();
        let storage = &server.hosted.projects[PROJECT].storage;
        let check_cache = || {
            let lease = storage
                .lease(Instant::now() + Duration::from_secs(10))
                .unwrap();
            let StoreKind::Economy(data) = &lease.stores.kind else {
                panic!("expected economy storage");
            };
            let cache = data.store.checkpoint_memory_status().unwrap().block_cache;
            assert_eq!(cache.limit_bytes, limit);
            assert!(cache.cached_bytes <= limit);
        };
        check_cache();
        server.owner(kv_put("key", "01")).unwrap();
        server.reclaim();
        check_cache();
        assert!(storage.close_economy_data(Duration::from_secs(10)));
        check_cache();
    }
}

#[test]
fn point_reads_require_an_inline_economy_store_and_explicit_zero_cache() {
    let directory = root();
    for settings in [
        json!({"economy_point_reads": false}),
        json!({"economy_point_reads": true}),
        json!({"economy_data_bytes": 64 << 20, "economy_point_reads": true,
               "economy_block_cache_bytes": 0}),
        json!({"economy_data_bytes": 64 << 20, "economy_point_reads": true,
               "economy_inline_values": false, "economy_block_cache_bytes": 0}),
        json!({"economy_data_bytes": 64 << 20, "economy_point_reads": true,
               "economy_inline_values": true}),
        json!({"economy_data_bytes": 64 << 20, "economy_point_reads": true,
               "economy_inline_values": true, "economy_block_cache_bytes": 1}),
        json!({"economy_data_bytes": 64 << 20, "economy_point_reads": true,
               "economy_inline_values": true, "economy_block_cache_bytes": 0,
               "economy_reclaim_reserve": false}),
    ] {
        assert!(
            Server::open(directory.path(), settings.clone()).is_err(),
            "{settings}"
        );
    }
    Server::open(
        directory.path(),
        json!({"economy_data_bytes": 64 << 20, "economy_point_reads": false}),
    )
    .unwrap();
}

#[test]
fn economy_point_reads_survive_reclaim_idle_wake_and_restart() {
    let directory = root();
    let open = || {
        Server::open(
            directory.path(),
            json!({
                "economy_data_bytes": 64 << 20,
                "economy_inline_values": true,
                "economy_point_reads": true,
                "economy_block_cache_bytes": 0,
                "idle_timeout_ms": 60_000,
            }),
        )
        .unwrap()
    };
    let check = |server: &Server| {
        assert_eq!(server.owner(kv_get("key")), Ok(json!("01")));
        let storage = &server.hosted.projects[PROJECT].storage;
        let lease = storage
            .lease(Instant::now() + Duration::from_secs(10))
            .unwrap();
        let StoreKind::Economy(data) = &lease.stores.kind else {
            panic!("expected economy storage");
        };
        let status = data.store.checkpoint_memory_status().unwrap();
        assert_eq!(status.effective_block_bytes, 4096);
        assert_eq!(status.block_cache.limit_bytes, 0);
        assert_eq!(status.block_cache.cached_bytes, 0);
    };
    let server = open();
    server.owner(kv_put("key", "01")).unwrap();
    server.reclaim();
    check(&server);
    let storage = &server.hosted.projects[PROJECT].storage;
    assert_eq!(
        storage.reap_idle(Instant::now() + Duration::from_secs(120)),
        None
    );
    assert!(matches!(
        storage.state.lock().lifecycle,
        Lifecycle::Closed { .. }
    ));
    check(&server);
    drop(server);
    check(&open());
}

fn schema() -> database_engine::CollectionSchema {
    serde_json::from_value(json!({"fields": [{
        "path": ["title"],
        "field_type": "String",
        "required": true,
        "nullable": false,
    }]}))
    .unwrap()
}

fn create(collection: &str) -> Operation {
    Operation::DocumentCreate {
        collection: collection.into(),
        schema: schema(),
    }
}

fn get(collection: &str, id: &str) -> Operation {
    Operation::DocumentGet {
        collection: collection.into(),
        id: id.into(),
    }
}

fn insert(collection: &str, id: &str, document: Value) -> Operation {
    Operation::DocumentInsert {
        collection: collection.into(),
        id: id.into(),
        document,
    }
}

fn replace(collection: &str, id: &str, document: Value) -> Operation {
    Operation::DocumentReplace {
        collection: collection.into(),
        id: id.into(),
        document,
    }
}

fn delete(collection: &str, id: &str) -> Operation {
    Operation::DocumentDelete {
        collection: collection.into(),
        id: id.into(),
    }
}

fn kv_put(key: &str, value_hex: &str) -> Operation {
    Operation::KvPut {
        key: key.into(),
        value_hex: value_hex.into(),
    }
}

fn kv_get(key: &str) -> Operation {
    Operation::KvGet { key: key.into() }
}

fn sql(read_only: bool) -> Operation {
    let statement = "SELECT 1".to_owned();
    let params = Vec::new();
    if read_only {
        Operation::SqlRead { statement, params }
    } else {
        Operation::Sql { statement, params }
    }
}

fn note(title: &str) -> Value {
    json!({"title": title})
}

fn sized(title: &str, bytes: usize) -> Value {
    json!({"title": title, "body": "x".repeat(bytes)})
}

#[test]
fn economy_serves_only_kv_until_documents_are_enabled() {
    for setting in [None, Some(false)] {
        let directory = root();
        let mut extra = json!({"economy_data_bytes": 8 << 20});
        if let Some(enabled) = setting {
            extra["economy_documents"] = json!(enabled);
        }
        let server = Server::open(directory.path(), extra).unwrap();
        assert_eq!(server.owner(kv_put("k", "01")), Ok(Value::Null));
        assert_eq!(server.owner(kv_get("k")), Ok(json!("01")));
        let before = server.used_bytes();
        for operation in [
            create("notes"),
            insert("notes", "a", note("a")),
            get("notes", "a"),
            replace("notes", "a", note("b")),
            delete("notes", "a"),
            sql(false),
            sql(true),
        ] {
            assert_eq!(
                server.owner(operation),
                Err(Failure::InvalidOperation),
                "{setting:?}"
            );
        }
        assert_eq!(server.used_bytes(), before);
    }
    // Enabling documents does not enable SQL.
    let directory = root();
    let server = Server::documents(directory.path(), 8 << 20);
    for operation in [sql(false), sql(true)] {
        assert_eq!(server.owner(operation), Err(Failure::InvalidOperation));
    }
    assert!(!directory.path().join("free/sql/records.log").exists());
}

#[test]
fn economy_documents_is_refused_without_economy_data() {
    for enabled in [true, false] {
        let directory = root();
        assert!(Server::open(directory.path(), json!({"economy_documents": enabled})).is_err());
    }
    assert!(Server::open(root().path(), json!({})).is_ok());
}

#[test]
fn economy_documents_keep_role_and_collection_scope_checks() {
    let directory = root();
    let server = Server::documents(directory.path(), 8 << 20);
    for credential in [
        "writer",
        "reader",
        "notes-writer",
        "notes-reader",
        "notes-write-only",
        "kv-admin",
    ] {
        assert_eq!(
            server.run(credential, create("notes")),
            Err(Failure::Forbidden),
            "{credential}"
        );
    }
    for collection in ["notes", "other"] {
        assert_eq!(server.owner(create(collection)), Ok(Value::Null));
    }
    for (credential, collection) in [("writer", "other"), ("notes-writer", "notes")] {
        let id = credential;
        assert_eq!(
            server.run(credential, insert(collection, id, note("one"))),
            Ok(Value::Null)
        );
        assert_eq!(
            server.run(credential, replace(collection, id, note("two"))),
            Ok(Value::Null)
        );
        assert_eq!(server.run(credential, get(collection, id)), Ok(note("two")));
        assert_eq!(
            server.run(credential, delete(collection, id)),
            Ok(json!(true))
        );
    }
    assert_eq!(
        server.run("notes-write-only", insert("notes", "w", note("w"))),
        Ok(Value::Null)
    );
    assert_eq!(server.run("reader", get("notes", "w")), Ok(note("w")));
    assert_eq!(server.run("notes-reader", get("notes", "w")), Ok(note("w")));
    let refused = [
        ("reader", insert("notes", "x", note("x"))),
        ("reader", replace("notes", "w", note("x"))),
        ("reader", delete("notes", "w")),
        ("notes-reader", insert("notes", "x", note("x"))),
        ("notes-reader", get("other", "w")),
        ("notes-writer", get("other", "w")),
        ("notes-writer", insert("other", "x", note("x"))),
        ("notes-writer", replace("other", "x", note("x"))),
        ("notes-writer", delete("other", "x")),
        ("notes-write-only", get("notes", "w")),
        ("kv-admin", get("notes", "w")),
        ("kv-admin", insert("notes", "x", note("x"))),
    ];
    for (credential, operation) in refused {
        assert_eq!(
            server.run(credential, operation),
            Err(Failure::Forbidden),
            "{credential}"
        );
    }
    let project = &server.hosted.projects[PROJECT];
    assert_eq!(
        project.execute(
            Request {
                version: protocol::VERSION,
                project: PROJECT.into(),
                credential: "owner".into(),
                token: protocol::hex(&[99; 32]),
                kv_layout: None,
                operation: get("notes", "w"),
            },
            Instant::now() + Duration::from_secs(10),
        ),
        Err(Failure::Unauthorized)
    );
    assert_eq!(server.owner(get("notes", "x")), Ok(Value::Null));
    assert_eq!(server.owner(get("notes", "w")), Ok(note("w")));
}

#[test]
fn economy_documents_enforce_the_collection_schema() {
    let directory = root();
    let server = Server::documents(directory.path(), 8 << 20);
    assert_eq!(server.owner(create("notes")), Ok(Value::Null));
    assert_eq!(
        server.owner(create("notes")),
        Err(Failure::InvalidOperation)
    );
    assert_eq!(
        server.owner(insert("notes", "a", note("a"))),
        Ok(Value::Null)
    );
    for bad in [json!({}), json!({"title": 1}), json!({"title": null})] {
        assert_eq!(
            server.owner(insert("notes", "b", bad.clone())),
            Err(Failure::InvalidOperation)
        );
        assert_eq!(
            server.owner(replace("notes", "a", bad)),
            Err(Failure::InvalidOperation)
        );
    }
    assert_eq!(server.owner(get("notes", "a")), Ok(note("a")));
    assert_eq!(server.owner(get("notes", "b")), Ok(Value::Null));
    assert_eq!(
        server.owner(insert("notes", "a", note("again"))),
        Err(Failure::InvalidOperation)
    );
    assert_eq!(
        server.owner(replace("notes", "missing", note("m"))),
        Err(Failure::NotFound)
    );
    assert_eq!(server.owner(delete("notes", "missing")), Ok(json!(false)));
    assert_eq!(
        server.owner(insert("absent", "a", note("a"))),
        Err(Failure::NotFound)
    );
    assert_eq!(
        server.owner(insert("notes", &"i".repeat(257), note("long"))),
        Err(Failure::InvalidOperation)
    );
}

#[test]
fn economy_quota_refuses_a_whole_document_mutation_and_reclaim_recovers() {
    const BODY: usize = 8 * 1024;
    let directory = root();
    let server = Server::documents(directory.path(), 1 << 20);
    assert_eq!(server.owner(create("notes")), Ok(Value::Null));
    assert_eq!(
        server.owner(insert("notes", "kept", sized("kept", BODY))),
        Ok(Value::Null)
    );
    // Replacements leave dead records that only a reclaim removes.
    let mut last = 0;
    let refusal = loop {
        match server.owner(replace(
            "notes",
            "kept",
            sized(&format!("v{}", last + 1), BODY),
        )) {
            Ok(_) => last += 1,
            Err(failure) => break failure,
        }
        assert!(last < 1000, "the quota must refuse a replacement");
    };
    assert_eq!(refusal, Failure::Limit);
    assert!(last > 0);
    let current = sized(&format!("v{last}"), BODY);
    // Refused mutations append nothing.
    let used = server.used_bytes();
    assert!(used <= 1 << 20);
    assert_eq!(
        server.owner(insert("notes", "refused", sized("refused", BODY))),
        Err(Failure::Limit)
    );
    assert_eq!(
        server.owner(replace("notes", "kept", sized("refused", BODY))),
        Err(Failure::Limit)
    );
    assert_eq!(server.used_bytes(), used);
    assert_eq!(server.owner(get("notes", "refused")), Ok(Value::Null));
    assert_eq!(server.owner(get("notes", "kept")), Ok(current.clone()));

    let report = server.reclaim();
    assert!(
        report["new_bytes"].as_u64() < report["old_bytes"].as_u64(),
        "{report}"
    );
    assert_eq!(server.owner(get("notes", "kept")), Ok(current));
    // A partially applied insert would now answer "already exists".
    assert_eq!(
        server.owner(insert("notes", "refused", sized("retried", BODY))),
        Ok(Value::Null)
    );
    assert_eq!(server.owner(delete("notes", "refused")), Ok(json!(true)));
}

#[test]
fn economy_documents_and_kv_share_one_quota() {
    const BODY: usize = 8 * 1024;
    let directory = root();
    let server = Server::documents(directory.path(), 1 << 20);
    assert_eq!(server.owner(create("notes")), Ok(Value::Null));
    let mut stored = 0;
    loop {
        match server.owner(insert("notes", &format!("d{stored}"), sized("d", BODY))) {
            Ok(_) => stored += 1,
            Err(failure) => {
                assert_eq!(failure, Failure::Limit);
                break;
            }
        }
        assert!(stored < 1000, "the quota must refuse an insert");
    }
    assert!(stored > 0);
    assert_eq!(
        server.owner(kv_put("k", &"ab".repeat(BODY))),
        Err(Failure::Limit)
    );
    assert_eq!(server.owner(kv_get("k")), Ok(Value::Null));
    for n in 0..stored {
        assert_eq!(
            server.owner(get("notes", &format!("d{n}"))),
            Ok(sized("d", BODY))
        );
    }
    assert_eq!(
        server.owner(get("notes", &format!("d{stored}"))),
        Ok(Value::Null)
    );
}

#[test]
fn economy_document_requests_past_their_deadline_change_nothing() {
    let directory = root();
    let server = Server::documents(directory.path(), 8 << 20);
    assert_eq!(server.owner(create("notes")), Ok(Value::Null));
    assert_eq!(
        server.owner(insert("notes", "a", note("a"))),
        Ok(Value::Null)
    );
    let used = server.used_bytes();
    for operation in [
        create("late"),
        insert("notes", "b", note("b")),
        get("notes", "a"),
        replace("notes", "a", note("late")),
        delete("notes", "a"),
    ] {
        assert_eq!(
            server.run_until("owner", operation, Instant::now()),
            Err(Failure::Timeout)
        );
    }
    assert_eq!(server.used_bytes(), used);
    assert_eq!(server.owner(get("notes", "a")), Ok(note("a")));
    assert_eq!(server.owner(get("notes", "b")), Ok(Value::Null));
    assert_eq!(server.owner(create("late")), Ok(Value::Null));
}

#[test]
fn economy_documents_survive_reboot_and_reclaim_apart_from_kv() {
    let directory = root();
    // KV keys that spell the document's id, collection and internal key.
    let lookalikes = ["a", "notes", "\0emda-document\u{1}D\0\u{5}notesa"];
    let server = Server::documents(directory.path(), 8 << 20);
    assert_eq!(server.owner(create("notes")), Ok(Value::Null));
    assert_eq!(
        server.owner(insert("notes", "a", note("first"))),
        Ok(Value::Null)
    );
    assert_eq!(
        server.owner(insert("notes", "gone", note("gone"))),
        Ok(Value::Null)
    );
    for key in lookalikes {
        assert_eq!(server.owner(kv_put(key, "0102")), Ok(Value::Null));
    }
    assert_eq!(server.owner(get("notes", "a")), Ok(note("first")));
    for n in 0..20 {
        assert_eq!(
            server.owner(replace("notes", "a", sized(&format!("v{n}"), 4096))),
            Ok(Value::Null)
        );
    }
    assert_eq!(server.owner(delete("notes", "gone")), Ok(json!(true)));
    assert_eq!(
        server.owner(Operation::KvDelete {
            key: "notes".into()
        }),
        Ok(Value::Null)
    );
    let check = |server: &Server| {
        assert_eq!(server.owner(get("notes", "a")), Ok(sized("v19", 4096)));
        assert_eq!(server.owner(get("notes", "gone")), Ok(Value::Null));
        for key in lookalikes {
            let expected = if key == "notes" {
                Value::Null
            } else {
                json!("0102")
            };
            assert_eq!(server.owner(kv_get(key)), Ok(expected), "{key:?}");
        }
        assert_eq!(
            server.owner(insert("notes", "bad", json!({}))),
            Err(Failure::InvalidOperation)
        );
    };
    check(&server);
    drop(server);

    let server = Server::documents(directory.path(), 8 << 20);
    check(&server);
    let report = server.reclaim();
    assert!(
        report["new_bytes"].as_u64() < report["old_bytes"].as_u64(),
        "{report}"
    );
    check(&server);
    drop(server);

    // Switching documents off keeps them on disk while KV serves.
    let server = Server::open(directory.path(), json!({"economy_data_bytes": 8 << 20})).unwrap();
    assert_eq!(
        server.owner(get("notes", "a")),
        Err(Failure::InvalidOperation)
    );
    assert_eq!(server.owner(kv_get("a")), Ok(json!("0102")));
    drop(server);

    let server = Server::documents(directory.path(), 8 << 20);
    check(&server);
    assert_eq!(
        server.owner(insert("notes", "after", note("after"))),
        Ok(Value::Null)
    );
}

#[test]
fn kv_keys_enforces_the_entire_prefix_before_wake_and_pages_both_profiles() {
    let list = |prefix: &str, after: Option<&str>, limit| Operation::KvKeys {
        prefix: prefix.to_owned(),
        after: after.map(str::to_owned),
        limit,
    };
    for economy in [false, true] {
        let directory = root();
        let mut extra = json!({"idle_timeout_ms": 5000, "data_log_bytes": 1048576});
        if economy {
            extra["economy_data_bytes"] = json!(8 << 20);
            extra["economy_documents"] = json!(true);
        }
        let server = Server::open(directory.path(), extra).unwrap();
        for prefix in ["", "k", "k/secret", "k/secret/a", "x"] {
            assert_eq!(
                server.run("nested", list(prefix, None, 3)),
                Err(Failure::Forbidden)
            );
        }
        for op in [
            list("", None, 0),
            list("", None, 129),
            list("k", Some("x"), 2),
            list("", Some(""), 1),
            list(&"λ".repeat(512), None, 1),
        ] {
            assert_eq!(server.owner(op), Err(Failure::InvalidRequest));
        }
        assert_eq!(
            server.owner(Operation::ProjectStatus).unwrap()["storage"],
            "closed"
        );
        server.owner(create("notes")).unwrap();
        server
            .owner(insert("notes", "hidden", note("document")))
            .unwrap();
        for key in ["k/a", "k/a1", "k/a2", "k/aé", "k/secret", "x"] {
            server
                .owner(Operation::KvPut {
                    key: key.into(),
                    value_hex: "01".into(),
                })
                .unwrap();
        }
        server
            .owner(Operation::KvDelete { key: "k/a1".into() })
            .unwrap();
        assert_eq!(
            server.run("nested", list("k/a", None, 2)).unwrap(),
            json!({"keys":["k/a","k/a2"],"next_after":"k/a2"})
        );
        assert_eq!(
            server.run("nested", list("k/a", Some("k/a2"), 2)).unwrap(),
            json!({"keys":["k/aé"],"next_after":null})
        );
        assert_eq!(
            server.run("reader", list("", None, 5)).unwrap(),
            json!({"keys":["k/a","k/a2","k/aé","k/secret","x"],"next_after":null})
        );
        assert_eq!(
            server.owner(list("", Some("x"), 2)).unwrap(),
            json!({"keys":[],"next_after":null})
        );
    }
}

#[test]
fn kv_keys_continues_at_the_last_emitted_key_when_json_escaping_fills_the_frame() {
    let page: Vec<_> = (0..128)
        .map(|i| kv_key(&format!("{}{:03}", "\0".repeat(1020), i)).unwrap())
        .collect();
    let result = kv_key_page(&page, 128).unwrap();
    let keys = result["keys"].as_array().unwrap();
    assert!(!keys.is_empty() && keys.len() < page.len());
    assert_eq!(keys.last().unwrap(), &result["next_after"]);
    let frame = protocol::response_frame(Ok(result)).unwrap();
    assert!(frame.len() <= protocol::MAX_FRAME + 4);
    assert_eq!(
        serde_json::from_slice::<Value>(&frame[4..]).unwrap()["ok"],
        true
    );
}

fn query(text: &str) -> Operation {
    Operation::SqlRead {
        statement: text.into(),
        params: vec![],
    }
}

fn statement(text: &str) -> Operation {
    Operation::Sql {
        statement: text.into(),
        params: vec![],
    }
}

#[test]
fn alternating_sql_reads_recheck_scope_and_bound_retained_text() {
    for options in [
        json!({}),
        json!({"economy_data_bytes": 8 << 20, "economy_sql": true}),
    ] {
        let dir = root();
        let server = Server::open(dir.path(), options).unwrap();
        let storage = &server.hosted.projects[PROJECT].storage;
        server
            .owner(statement(
                "CREATE TABLE notes (id INTEGER PRIMARY KEY, tenant TEXT)",
            ))
            .unwrap();
        server
            .owner(statement("INSERT INTO notes VALUES (1,'red'), (2,'blue')"))
            .unwrap();
        let a = "SELECT id FROM notes ORDER BY id";
        let b = "SELECT tenant FROM notes ORDER BY id";
        let check = |sql, all, scoped| {
            assert_eq!(server.owner(query(sql)).unwrap()["rows"], all);
            assert_eq!(server.run("tenant", query(sql)).unwrap()["rows"], scoped);
            assert_eq!(
                server.run("notes-reader", query(sql)),
                Err(Failure::Forbidden)
            );
        };
        check(a, json!([[1], [2]]), json!([[1]]));
        let first = storage.cached_statement(a).unwrap();
        check(b, json!([["red"], ["blue"]]), json!([["red"]]));
        let second = storage.cached_statement(b).unwrap();
        check(a, json!([[1], [2]]), json!([[1]]));
        check(b, json!([["red"], ["blue"]]), json!([["red"]]));
        assert!(Arc::ptr_eq(&first, &storage.cached_statement(a).unwrap()));
        assert!(Arc::ptr_eq(&second, &storage.cached_statement(b).unwrap()));

        let c = "SELECT id FROM notes WHERE tenant = 'İ'";
        // The third statement is executed without evicting a reused pair.
        // Only real requests touch the two cached entries during this cycle.
        for _ in 0..4 {
            assert_eq!(server.owner(query(c)).unwrap()["rows"], json!([]));
            assert!(storage.cached_statement(c).is_none());
            check(a, json!([[1], [2]]), json!([[1]]));
            check(b, json!([["red"], ["blue"]]), json!([["red"]]));
        }
        assert!(Arc::ptr_eq(&first, &storage.cached_statement(a).unwrap()));
        assert!(Arc::ptr_eq(&second, &storage.cached_statement(b).unwrap()));

        // Only the owner reuses A here. This also tests the early
        // return from the economy reader. The unused B must yield.
        server.owner(query(c)).unwrap();
        assert_eq!(server.owner(query(a)).unwrap()["rows"], json!([[1], [2]]));
        // Neither an unauthorized reader nor a failed execution should
        // keep B hot and force C out. The owner uses the economy fast path.
        assert_eq!(
            server.run("notes-reader", query(b)),
            Err(Failure::Forbidden)
        );
        for credential in ["owner", "tenant"] {
            assert_eq!(
                server.run(
                    credential,
                    Operation::SqlRead {
                        statement: b.into(),
                        params: vec![json!(1)],
                    },
                ),
                Err(Failure::InvalidOperation)
            );
        }
        server.owner(query(c)).unwrap();
        assert!(Arc::ptr_eq(&first, &storage.cached_statement(a).unwrap()));
        assert!(storage.cached_statement(b).is_none());
        assert!(storage.cached_statement(c).is_some());

        let padded = format!("{a:width$}", width = MAX_CACHED_STATEMENT_BYTES - c.len());
        server.owner(query(&padded)).unwrap();
        assert!(storage.cached_statement(&padded).is_none());
        server.owner(query(&padded)).unwrap();
        assert!(storage.cached_statement(a).is_none());
        assert!(storage.cached_statement(c).is_some());
        assert!(storage.cached_statement(&padded).is_some());
        // Successful scoped reads count even if no row matches.
        assert_eq!(server.run("tenant", query(c)).unwrap()["rows"], json!([]));
        let over = format!("{padded} ");
        server.owner(query(&over)).unwrap();
        assert!(storage.cached_statement(&over).is_none());
        server.owner(query(&over)).unwrap();
        assert!(storage.cached_statement(&padded).is_none());
        assert!(storage.cached_statement(c).is_none());
        assert!(storage.cached_statement(&over).is_some());
        let huge = format!("{a:width$}", width = MAX_CACHED_STATEMENT_BYTES + 1);
        server.owner(query(&huge)).unwrap();
        assert!(storage.cached_statement(&huge).is_none());
        assert!(storage.cached_statement(&over).is_some());
    }
}

#[test]
fn economy_sql_scopes_and_same_named_documents_survive_reclaim_and_restart() {
    let dir = root();
    let options =
        json!({"economy_data_bytes": 8 << 20, "economy_sql": true, "economy_documents":true});
    let server = Server::open(dir.path(), options.clone()).unwrap();
    server.owner(create("notes")).unwrap();
    server
        .owner(insert("notes", "1", note("private doc")))
        .unwrap();
    server.owner(kv_put("1", "01")).unwrap();
    let ddl = "CREATE TABLE notes (id INTEGER, tenant VARCHAR(16), title VARCHAR(64) NOT NULL, PRIMARY KEY (tenant, id), UNIQUE (tenant, title))";
    assert_eq!(
        server.run("writer", statement(ddl)),
        Err(Failure::Forbidden)
    );
    server.owner(statement(ddl)).unwrap();
    assert_eq!(
        server.owner(statement("CREATE INDEX by_tenant ON notes(tenant)")),
        Err(Failure::InvalidOperation)
    );
    server
        .owner(statement(
            "INSERT INTO notes VALUES (1,'red','sql one'), (2,'blue','sql two')",
        ))
        .unwrap();
    assert_eq!(
        server.run(
            "tenant",
            statement("INSERT INTO notes VALUES (3,'blue','blocked')")
        ),
        Err(Failure::Forbidden)
    );
    assert_eq!(
        server.run("tenant", get("notes", "1")),
        Err(Failure::Forbidden)
    );
    assert_eq!(
        server.run("notes-reader", query("SELECT title FROM notes")),
        Err(Failure::Forbidden)
    );
    assert_eq!(
        server
            .run("tenant", statement("UPDATE notes SET title = 'updated'"))
            .unwrap()["rows"],
        1
    );
    let check = |server: &Server| {
        assert_eq!(
            server
                .run("tenant", query("SELECT title FROM notes"))
                .unwrap()["rows"],
            json!([["updated"]])
        );
        assert_eq!(
            server
                .owner(query("SELECT id FROM notes WHERE title='sql two'"))
                .unwrap()["rows"],
            json!([[2]])
        );
        assert_eq!(
            server.owner(get("notes", "1")).unwrap(),
            note("private doc")
        );
        assert_eq!(server.owner(kv_get("1")).unwrap(), "01");
    };
    check(&server);
    server.reclaim();
    check(&server);
    drop(server);
    let off = Server::documents(dir.path(), 8 << 20);
    assert_eq!(
        off.owner(query("SELECT * FROM notes")),
        Err(Failure::InvalidOperation)
    );
    assert_eq!(off.owner(get("notes", "1")).unwrap(), note("private doc"));
    drop(off);
    let server = Server::open(dir.path(), options).unwrap();
    check(&server);
    assert_eq!(
        server.owner(statement("DROP TABLE notes")),
        Err(Failure::InvalidOperation)
    );
    assert_eq!(
        server.owner(statement("DELETE FROM notes")).unwrap()["rows"],
        2
    );
    assert_eq!(
        server.owner(query("SELECT id FROM notes")).unwrap()["rows"],
        json!([])
    );
    assert_eq!(
        server.owner(get("notes", "1")).unwrap(),
        note("private doc")
    );
    assert!(!dir.path().join(PROJECT).join("sql/records.log").exists());
}

#[test]
fn economy_admission_budget_is_scoped_and_refusals_are_counted_at_the_source() {
    let dir = root();
    for invalid in [
        json!({"economy_admission_wait_ms": 50}),
        json!({"economy_data_bytes": 8 << 20, "economy_admission_wait_ms": 50}),
        json!({"economy_data_bytes": 8 << 20, "economy_sql": false, "economy_admission_wait_ms": 50}),
        json!({"economy_data_bytes": 8 << 20, "economy_sql": true, "economy_admission_wait_ms": 0}),
        json!({"economy_data_bytes": 8 << 20, "economy_sql": true, "economy_admission_wait_ms": 501}),
    ] {
        assert!(Server::open(dir.path(), invalid).is_err());
    }
    let server = Server::open(
        dir.path(),
        json!({
            "economy_data_bytes": 8 << 20, "economy_sql": true, "economy_admission_wait_ms": 1
        }),
    )
    .unwrap();
    let project = &server.hosted.projects[PROJECT];
    let gate = project.storage.economy_sql.as_ref().unwrap();
    let held = gate
        .enter(true, Instant::now() + Duration::from_secs(1))
        .unwrap();
    let ddl = "CREATE TABLE t (id INTEGER PRIMARY KEY)";
    assert_eq!(server.owner(statement(ddl)), Err(Failure::Busy));
    assert_eq!(
        server.run("reader", Operation::ProjectStatus),
        Err(Failure::Forbidden)
    );
    drop(held);
    let permits: Vec<_> = (0..ECONOMY_TRANSACTIONS)
        .map(|_| {
            gate.transactions
                .enter(1, Instant::now() + Duration::from_secs(1))
                .unwrap()
        })
        .collect();
    assert!(matches!(
        gate.enter(false, Instant::now() + Duration::from_secs(1)),
        Err(Failure::Busy)
    ));
    assert!(matches!(
        gate.enter(false, Instant::now()),
        Err(Failure::Timeout)
    ));
    drop(permits);
    let opened = std::mem::replace(
        &mut project.storage.state.lock().lifecycle,
        Lifecycle::Transitioning,
    );
    let transition = Transition::new(&project.storage);
    assert_eq!(server.owner(statement(ddl)), Err(Failure::Busy));
    transition.finish(opened);
    let status = server.owner(Operation::ProjectStatus).unwrap();
    assert_eq!(
        status["economy_admission"],
        json!({
            "wait_ms":1, "statement":{"expired":1,"full":0,"deadline":0},
            "transaction":{"expired":1,"full":0,"deadline":1}, "sql_storage_busy":1
        })
    );
    // None of the rejected requests created the table.
    server.owner(statement(ddl)).unwrap();
}

#[test]
fn sql_follower_uses_one_permit_and_does_not_replay_a_reclaim_waiter() {
    let dir = root();
    let server = Server::open(
        dir.path(),
        json!({
            "economy_data_bytes": 8 << 20, "economy_sql": true,
            "economy_admission_wait_ms": 500, "economy_reclaim_wait_ms": 500
        }),
    )
    .unwrap();
    server
        .owner(statement("CREATE TABLE t (id INTEGER PRIMARY KEY)"))
        .unwrap();
    let storage = &server.hosted.projects[PROJECT].storage;
    let gate = storage.economy_sql.as_ref().unwrap();
    for success in [false, true] {
        let opened = std::mem::replace(
            &mut storage.state.lock().lifecycle,
            Lifecycle::Reclaiming(Arc::default()),
        );
        let transition = Transition::new(storage);
        std::thread::scope(|scope| {
            let first = scope.spawn(|| server.owner(statement("INSERT INTO t VALUES (1)")));
            wait_for_reclaim_waiters(storage, 1);
            let second = scope.spawn(|| server.owner(query("SELECT id FROM t")));
            let until = Instant::now() + Duration::from_secs(2);
            while gate.sql.state.lock().queued.is_empty() {
                assert!(Instant::now() < until);
                std::thread::yield_now();
            }
            assert_eq!(gate.transactions.state.lock().running, 1);
            transition.complete(opened, success);
            let write = first.join().unwrap();
            let read = second.join().unwrap().unwrap();
            if success {
                assert_eq!(write.unwrap()["rows"], 1);
                assert_eq!(read["rows"], json!([[1]]));
            } else {
                assert_eq!(write, Err(Failure::Busy));
                assert_eq!(read["rows"], json!([]));
            }
        });
    }
    assert_eq!(gate.sql_storage_busy.load(Ordering::Relaxed), 1);
    assert_eq!(gate.transactions.state.lock().running, 0);
}

#[test]
fn economy_statement_queue_stays_bounded_with_longer_wait() {
    let dir = root();
    let server = Server::open(
        dir.path(),
        json!({
            "economy_data_bytes": 8 << 20, "economy_sql": true, "economy_admission_wait_ms": 500
        }),
    )
    .unwrap();
    let gate = server.hosted.projects[PROJECT]
        .storage
        .economy_sql
        .as_ref()
        .unwrap();
    assert_eq!(gate.wait, Duration::from_millis(500));
    let deadline = || Instant::now() + Duration::from_secs(5);
    let held = gate.enter(true, deadline()).unwrap();
    // Fill the FIFO directly with a longer deadline to avoid timing the scheduler.
    std::thread::scope(|scope| {
        for _ in 0..gate.sql.max_queued {
            scope.spawn(|| drop(gate.sql.enter(1, deadline()).unwrap()));
        }
        let until = deadline();
        while gate.sql.state.lock().queued.len() < gate.sql.max_queued {
            assert!(Instant::now() < until);
            std::thread::yield_now();
        }
        assert!(matches!(gate.enter(true, deadline()), Err(Failure::Busy)));
        assert_eq!(
            gate.statement_refusals.status(),
            json!({"full":1,"expired":0,"deadline":0})
        );
        drop(held);
    });
    assert!(gate.sql.state.lock().queued.is_empty());
    assert_eq!(gate.transactions.state.lock().running, 0);
}

#[test]
fn economy_sql_limits_admission_and_read_only_requests() {
    assert!(Server::open(root().path(), json!({"economy_sql":true})).is_err());
    let dir = root();
    let server = Server::open(
        dir.path(),
        json!({"economy_data_bytes": 8 << 20, "economy_sql":true}),
    )
    .unwrap();
    let ddl = "CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)";
    let gate = server.hosted.projects[PROJECT]
        .storage
        .economy_sql
        .as_ref()
        .unwrap();
    let held = gate
        .enter(true, Instant::now() + Duration::from_secs(1))
        .unwrap();
    assert_eq!(server.owner(statement(ddl)), Err(Failure::Busy));
    let status = server.owner(Operation::ProjectStatus).unwrap();
    assert_eq!(status["economy_admission"]["wait_ms"], 50);
    assert_eq!(status["economy_admission"]["statement"]["expired"], 1);
    assert_eq!(status["requests"]["busy"], 0);
    server.owner(kv_put("still-alive", "02")).unwrap();
    drop(held);
    assert_eq!(server.owner(query(ddl)), Err(Failure::InvalidOperation));
    server.owner(statement(ddl)).unwrap();
    assert_eq!(
        server.owner(Operation::Sql {
            statement: "INSERT INTO t VALUES (1,?)".into(),
            params: vec![json!("x".repeat(513))]
        }),
        Err(Failure::Limit)
    );
    assert_eq!(
        server.owner(query("SELECT id FROM t")).unwrap()["rows"],
        json!([])
    );
    assert_eq!(
        server.owner(create("notes")),
        Err(Failure::InvalidOperation)
    );
}

#[test]
fn economy_sql_quota_rejection_is_atomic_across_reclaim() {
    let dir = root();
    let options = json!({"economy_data_bytes": 1 << 20, "economy_sql":true});
    let server = Server::open(dir.path(), options.clone()).unwrap();
    server
        .owner(statement(
            "CREATE TABLE quota_test (id INTEGER PRIMARY KEY, v TEXT NOT NULL)",
        ))
        .unwrap();
    let rows = (0..32)
        .map(|id| format!("({id},'initial')"))
        .collect::<Vec<_>>()
        .join(",");
    server
        .owner(statement(&format!("INSERT INTO quota_test VALUES {rows}")))
        .unwrap();
    let mut last = None;
    for n in 0..128 {
        let text = format!("{n:04}{}", "q".repeat(500));
        let write = Operation::Sql {
            statement: "UPDATE quota_test SET v = ?".into(),
            params: vec![json!(text)],
        };
        match server.owner(write) {
            Ok(value) => {
                assert_eq!(value["rows"], 32);
                last = Some(text);
            }
            Err(Failure::Limit) => break,
            other => panic!("unexpected SQL mutation outcome {other:?}"),
        }
        assert!(n < 127, "quota did not stop appends");
    }
    let last = last.unwrap();
    let verify = |server: &Server| {
        assert_eq!(
            server
                .owner(query("SELECT v FROM quota_test ORDER BY id"))
                .unwrap()["rows"],
            Value::Array(vec![json!([last]); 32])
        );
        assert!(server.used_bytes() <= 1 << 20);
    };
    verify(&server);
    server.reclaim();
    verify(&server);
    drop(server);
    let server = Server::open(dir.path(), options).unwrap();
    verify(&server);
    server
        .owner(statement("UPDATE quota_test SET v = 'back'"))
        .unwrap();
}

#[test]
fn mixed_admission_releases_sql_on_timeout_and_never_blocks_kv() {
    let dir = root();
    let server = Server::open(
        dir.path(),
        json!({"economy_data_bytes": 8 << 20, "economy_sql":true, "economy_documents":true}),
    )
    .unwrap();
    let gate = server.hosted.projects[PROJECT]
        .storage
        .economy_sql
        .as_ref()
        .unwrap();
    let deadline = || Instant::now() + Duration::from_millis(5);
    let permits: Vec<_> = (0..ECONOMY_TRANSACTIONS)
        .map(|_| {
            gate.enter(false, Instant::now() + Duration::from_secs(1))
                .unwrap()
        })
        .collect();
    let ddl = "CREATE TABLE t (id INTEGER PRIMARY KEY)";
    assert_eq!(
        server.run_until("owner", statement(ddl), deadline()),
        Err(Failure::Timeout)
    );
    assert_eq!(gate.sql.state.lock().running, 0);
    assert_eq!(
        server.run_until("owner", create("notes"), deadline()),
        Err(Failure::Timeout)
    );
    assert!(gate.transactions.state.lock().queued.is_empty());
    server.owner(kv_put("unrelated", "01")).unwrap();
    drop(permits);
    server.owner(statement(ddl)).unwrap();
    server.owner(create("notes")).unwrap();
}

#[test]
fn repeated_economy_reads_rebind_after_ddl_and_obey_each_credential() {
    let dir = root();
    let server = Server::open(
        dir.path(),
        json!({"economy_data_bytes":8 << 20,"economy_sql":true}),
    )
    .unwrap();
    server
        .owner(statement(
            "CREATE TABLE notes (id INTEGER PRIMARY KEY, tenant VARCHAR(16))",
        ))
        .unwrap();
    server
        .owner(statement("INSERT INTO notes VALUES (1,'red'),(2,'blue')"))
        .unwrap();
    let read = |id: i64| Operation::SqlRead {
        statement: "SELECT * FROM notes WHERE id = ?".into(),
        params: vec![json!(id)],
    };
    for id in [1, 2, 1, 2] {
        let tenant = if id == 1 { "red" } else { "blue" };
        assert_eq!(
            server.owner(read(id)).unwrap()["rows"],
            json!([[id, tenant]])
        );
    }
    assert_eq!(server.run("notes-reader", read(2)), Err(Failure::Forbidden));
    assert_eq!(server.run("tenant", read(2)).unwrap()["rows"], json!([]));
    assert_eq!(
        server.run("tenant", read(1)).unwrap()["rows"],
        json!([[1, "red"]])
    );
    server
        .owner(statement("ALTER TABLE notes ADD COLUMN n INTEGER"))
        .unwrap();
    assert_eq!(
        server.owner(read(2)).unwrap()["rows"],
        json!([[2, "blue", null]])
    );
    server
        .owner(statement("UPDATE notes SET n=8 WHERE id=2"))
        .unwrap();
    assert_eq!(
        server.owner(read(2)).unwrap()["rows"],
        json!([[2, "blue", 8]])
    );
    assert_eq!(server.run("tenant", read(2)).unwrap()["rows"], json!([]));
}

fn wait_for_reclaim_waiters(storage: &ProjectStorage, expected: usize) {
    let until = Instant::now() + Duration::from_secs(5);
    loop {
        if let Lifecycle::Reclaiming(active) = &storage.state.lock().lifecycle {
            if Arc::strong_count(active) == 1 + expected {
                return;
            }
        }
        assert!(Instant::now() < until, "missing {expected} reclaim waiters");
        std::thread::yield_now();
    }
}

#[test]
fn reclaim_wait_is_economy_only_bounded_and_respects_deadlines() {
    let directory = root();
    for spec in [
        json!({"economy_reclaim_wait_ms": 0}),
        json!({"economy_data_bytes": 64 << 20, "economy_reclaim_wait_ms": 501}),
    ] {
        assert!(Server::open(directory.path(), spec).is_err());
    }
    let server = Server::open(
        directory.path(),
        json!({
            "economy_data_bytes":64 << 20, "economy_reclaim_wait_ms":500
        }),
    )
    .unwrap();
    let storage = &server.hosted.projects[PROJECT].storage;
    let deadline = || Instant::now() + Duration::from_secs(5);
    // Drive the transition directly so filesystem sync latency cannot
    // consume a legitimate waiter's budget while testing the queue cap.
    let opened = std::mem::replace(
        &mut storage.state.lock().lifecycle,
        Lifecycle::Reclaiming(Arc::default()),
    );
    assert!(matches!(opened, Lifecycle::Open(_)));
    let transition = Transition::new(storage);
    std::thread::scope(|scope| {
        assert_eq!(server.owner(Operation::ProjectWake), Err(Failure::Busy));
        assert_eq!(
            server.run("reader", kv_put("denied", "00")),
            Err(Failure::Forbidden)
        );
        assert_eq!(
            server.run_until(
                "owner",
                kv_put("expired", "ff"),
                Instant::now() + Duration::from_millis(5)
            ),
            Err(Failure::Timeout)
        );
        assert!(matches!(
            storage.lease_with_wait(deadline(), Duration::from_millis(3)),
            Err(Failure::Busy)
        ));
        let pending = scope.spawn(|| server.owner(kv_put("saved", "ab")));
        let mut followers = Vec::new();
        for _ in 1..MAX_RECLAIM_WAITERS {
            followers.push(scope.spawn(|| {
                storage
                    .lease_with_wait(deadline(), storage.economy_reclaim_wait)
                    .map(drop)
            }));
        }
        wait_for_reclaim_waiters(storage, MAX_RECLAIM_WAITERS);
        assert_eq!(server.owner(kv_put("overflow", "11")), Err(Failure::Busy));
        transition.complete(opened, true);
        assert_eq!(pending.join().unwrap(), Ok(Value::Null));
        for follower in followers {
            assert_eq!(follower.join().unwrap(), Ok(()));
        }
    });
    assert_eq!(server.owner(kv_get("saved")), Ok(json!("ab")));
    for key in ["denied", "expired", "overflow"] {
        assert_eq!(server.owner(kv_get(key)), Ok(Value::Null));
    }
}

#[test]
fn failed_reclaim_wakes_waiters_without_applying_their_writes() {
    let directory = root();
    let server = Server::open(
        directory.path(),
        json!({
            "economy_data_bytes":64 << 20, "economy_reclaim_wait_ms":500
        }),
    )
    .unwrap();
    let storage = &server.hosted.projects[PROJECT].storage;
    server.owner(kv_put("key", "01")).unwrap();
    // Drive both rollback to the old generation and an interrupted
    // transition. Neither is a successful exchange.
    for rollback in [true, false] {
        let old = std::mem::replace(
            &mut storage.state.lock().lifecycle,
            Lifecycle::Reclaiming(Arc::default()),
        );
        let transition = Transition::new(storage);
        std::thread::scope(|scope| {
            let write = scope.spawn(|| server.owner(kv_put("key", "02")));
            wait_for_reclaim_waiters(storage, 1);
            if rollback {
                transition.finish(old);
            } else {
                drop(old);
                drop(transition);
            }
            assert_eq!(write.join().unwrap(), Err(Failure::Busy));
        });
        assert_eq!(server.owner(kv_get("key")), Ok(json!("01")));
    }
}
