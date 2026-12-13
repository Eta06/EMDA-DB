//! Shared synthetic workload for v0.9.0 packed SQL and fixed KV shard fixtures.
//! Uses only APIs present in v0.9.0 so either revision can generate, read, or advance it.

#[cfg(any(feature = "packed-sql", feature = "server"))]
use database_engine::Store;
#[cfg(any(feature = "packed-sql", feature = "server"))]
use std::fs;
#[cfg(any(feature = "packed-sql", feature = "server"))]
use std::path::Path;

#[cfg(any(feature = "packed-sql", feature = "server"))]
pub const EMPTY_LOG: &[u8] = include_bytes!("../v2-empty-records.log");
#[cfg(any(feature = "packed-sql", feature = "server"))]
pub const EMPTY_STATE: &[u8] = include_bytes!("../v2-empty-commit.state");

#[cfg(any(feature = "packed-sql", feature = "server"))]
pub fn install_empty(path: &Path) {
    fs::create_dir_all(path).unwrap();
    fs::write(path.join("records.log"), EMPTY_LOG).unwrap();
    fs::write(path.join("commit.state"), EMPTY_STATE).unwrap();
    fs::write(path.join("store.lock"), []).unwrap();
}

#[cfg(feature = "packed-sql")]
pub mod packed {
    use super::*;
    use database_engine::{DocumentDatabase, SqlDatabase, SqlOutcome, SqlValue};

    /// Public synthetic test authentication key for the frozen `EMDASPK1` file.
    pub const PACKED_KEY: [u8; 32] = [51; 32];
    pub const PACKED_TABLE: &str = "events";
    pub const PACKED_FILE: &str = "events.pack";

    fn run(sql: &SqlDatabase<'_>, statement: &str, params: &[SqlValue]) -> SqlOutcome {
        sql.execute(statement, params)
            .unwrap_or_else(|error| panic!("{statement}: {error}"))
    }

    pub fn write(root: &Path) {
        let store_dir = root.join("packed-sql");
        install_empty(&store_dir);
        let store = Store::open(&store_dir).unwrap();
        let sql = SqlDatabase::new(DocumentDatabase::new(&store));
        run(
            &sql,
            "CREATE TABLE events (\
             id INTEGER PRIMARY KEY, \
             active BOOLEAN NOT NULL, \
             tiny INTEGER NOT NULL, \
             small INTEGER NOT NULL, \
             medium INTEGER NOT NULL, \
             wide INTEGER NOT NULL)",
            &[],
        );
        // Consecutive primary keys 1..=4 exercise RUN encoding; the remaining
        // columns cover BOOL plus 1-, 2-, 4-, and 8-byte signed integer widths.
        let initial_rows: [(i64, bool, i64, i64, i64, i64); 4] = [
            (1, true, -5, -300, -70_000, i64::MIN),
            (2, false, 0, 0, 0, -1),
            (3, true, 7, 256, 65_536, 42),
            (4, false, 127, 32_767, 2_000_000, i64::MAX),
        ];
        for (id, active, tiny, small, medium, wide) in initial_rows {
            run(
                &sql,
                "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)",
                &[
                    SqlValue::Integer(id),
                    SqlValue::Boolean(active),
                    SqlValue::Integer(tiny),
                    SqlValue::Integer(small),
                    SqlValue::Integer(medium),
                    SqlValue::Integer(wide),
                ],
            );
        }
        assert!(
            sql.enable_packed_scans(PACKED_TABLE, &root.join(PACKED_FILE), PACKED_KEY)
                .unwrap()
        );
        assert_eq!(sql.packed_scan_publication_error(), None);
    }

    pub fn advance(store_dir: &Path) {
        let store = Store::open(store_dir).unwrap();
        let sql = SqlDatabase::new(DocumentDatabase::new(&store));
        run(
            &sql,
            "UPDATE events SET active = FALSE, tiny = 12 WHERE id = 1",
            &[],
        );
        run(&sql, "DELETE FROM events WHERE id = 2", &[]);
        run(
            &sql,
            "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)",
            &[
                SqlValue::Integer(10),
                SqlValue::Boolean(true),
                SqlValue::Integer(-128),
                SqlValue::Integer(-32_768),
                SqlValue::Integer(100_000),
                SqlValue::Integer(9_000_000_000_000),
            ],
        );
    }

    pub fn check_attached(store_dir: &Path, pack_path: &Path, advanced: bool) {
        let store = Store::open(store_dir).unwrap();
        let sql = SqlDatabase::new(DocumentDatabase::new(&store));
        assert!(
            sql.attach_packed_scans(PACKED_TABLE, pack_path, PACKED_KEY, None)
                .unwrap(),
            "expected packed SQL artifact to attach"
        );
        check_queries(&sql, advanced);
    }

    pub fn check_queries(sql: &SqlDatabase<'_>, advanced: bool) {
        let expected_rows: Vec<Vec<SqlValue>> = if advanced {
            vec![
                vec![
                    SqlValue::Integer(1),
                    SqlValue::Boolean(false),
                    SqlValue::Integer(12),
                    SqlValue::Integer(-300),
                    SqlValue::Integer(-70_000),
                    SqlValue::Integer(i64::MIN),
                ],
                vec![
                    SqlValue::Integer(3),
                    SqlValue::Boolean(true),
                    SqlValue::Integer(7),
                    SqlValue::Integer(256),
                    SqlValue::Integer(65_536),
                    SqlValue::Integer(42),
                ],
                vec![
                    SqlValue::Integer(4),
                    SqlValue::Boolean(false),
                    SqlValue::Integer(127),
                    SqlValue::Integer(32_767),
                    SqlValue::Integer(2_000_000),
                    SqlValue::Integer(i64::MAX),
                ],
                vec![
                    SqlValue::Integer(10),
                    SqlValue::Boolean(true),
                    SqlValue::Integer(-128),
                    SqlValue::Integer(-32_768),
                    SqlValue::Integer(100_000),
                    SqlValue::Integer(9_000_000_000_000),
                ],
            ]
        } else {
            vec![
                vec![
                    SqlValue::Integer(1),
                    SqlValue::Boolean(true),
                    SqlValue::Integer(-5),
                    SqlValue::Integer(-300),
                    SqlValue::Integer(-70_000),
                    SqlValue::Integer(i64::MIN),
                ],
                vec![
                    SqlValue::Integer(2),
                    SqlValue::Boolean(false),
                    SqlValue::Integer(0),
                    SqlValue::Integer(0),
                    SqlValue::Integer(0),
                    SqlValue::Integer(-1),
                ],
                vec![
                    SqlValue::Integer(3),
                    SqlValue::Boolean(true),
                    SqlValue::Integer(7),
                    SqlValue::Integer(256),
                    SqlValue::Integer(65_536),
                    SqlValue::Integer(42),
                ],
                vec![
                    SqlValue::Integer(4),
                    SqlValue::Boolean(false),
                    SqlValue::Integer(127),
                    SqlValue::Integer(32_767),
                    SqlValue::Integer(2_000_000),
                    SqlValue::Integer(i64::MAX),
                ],
            ]
        };

        assert_eq!(
            run(
                sql,
                "SELECT id, active, tiny, small, medium, wide FROM events ORDER BY id",
                &[],
            ),
            SqlOutcome::Rows {
                columns: vec![
                    "id".into(),
                    "active".into(),
                    "tiny".into(),
                    "small".into(),
                    "medium".into(),
                    "wide".into(),
                ],
                rows: expected_rows,
            }
        );

        let expected_active: Vec<Vec<SqlValue>> = if advanced {
            vec![
                vec![SqlValue::Integer(3), SqlValue::Integer(7)],
                vec![SqlValue::Integer(10), SqlValue::Integer(-128)],
            ]
        } else {
            vec![
                vec![SqlValue::Integer(1), SqlValue::Integer(-5)],
                vec![SqlValue::Integer(3), SqlValue::Integer(7)],
            ]
        };
        assert_eq!(
            run(
                sql,
                "SELECT id, tiny FROM events WHERE active = TRUE ORDER BY id",
                &[],
            ),
            SqlOutcome::Rows {
                columns: vec!["id".into(), "tiny".into()],
                rows: expected_active,
            }
        );

        let (count, sum_tiny, sum_small, sum_medium) = if advanced {
            (4, 18, -45, 2_095_536)
        } else {
            (4, 129, 32_723, 1_995_536)
        };
        assert_eq!(
            run(
                sql,
                "SELECT COUNT(*), SUM(tiny), SUM(small), SUM(medium) FROM events",
                &[],
            ),
            SqlOutcome::Rows {
                columns: vec![
                    "count(*)".into(),
                    "sum(tiny)".into(),
                    "sum(small)".into(),
                    "sum(medium)".into(),
                ],
                rows: vec![vec![
                    SqlValue::Integer(count),
                    SqlValue::Integer(sum_tiny),
                    SqlValue::Integer(sum_small),
                    SqlValue::Integer(sum_medium),
                ]],
            }
        );
    }
}

#[cfg(feature = "server")]
pub mod shards {
    use super::*;
    use database_engine::kv_shard::{self, KvShard};
    use database_engine::remote::kv_shard_index;

    pub const LAYOUT: &str = "events-v1";
    pub const SHARD_COUNT: u16 = 2;
    pub const WITNESS_KEY: &[u8] = b"\0emda.kv-shard.v1";

    pub fn shard(index: u16) -> KvShard {
        KvShard {
            layout: LAYOUT.into(),
            index,
            count: SHARD_COUNT,
        }
    }

    pub fn kv_key(name: &str) -> Vec<u8> {
        let mut raw = Vec::with_capacity(1 + name.len());
        raw.push(b'K');
        raw.extend_from_slice(name.as_bytes());
        raw
    }

    /// Deterministic synthetic keys whose SHA-256 shard routing is verified against v0.9.0.
    pub fn initial_entries() -> Vec<(&'static str, &'static [u8])> {
        vec![
            ("alpha", b"one"),
            ("beta", b"two"),
            ("gamma", b"three"),
            ("delta", b""),
            ("bin/item", b"\x00\x01\xfe\xff"),
        ]
    }

    pub fn write(root: &Path) {
        let mut stores = Vec::new();
        for index in 0..SHARD_COUNT {
            let dir = root.join(format!("shard-{index:03}"));
            let data_dir = dir.join("data");
            let sql_dir = dir.join("sql");
            install_empty(&data_dir);
            install_empty(&sql_dir);
            let mut data = Store::open(&data_dir).unwrap();
            let mut sql = Store::open(&sql_dir).unwrap();
            kv_shard::bind(&mut data, &mut sql, Some(&shard(index))).unwrap();
            stores.push((data, sql));
        }

        // Write initial synthetic entries routed by SHA-256 prefix modulo SHARD_COUNT.
        let mut saw = [false; 2];
        for (name, value) in initial_entries() {
            let owner = usize::from(kv_shard_index(name, SHARD_COUNT).unwrap());
            saw[owner] = true;
            stores[owner].0.put(&kv_key(name), value).unwrap();
        }
        assert!(saw.iter().all(|&present| present));

        // Exercise overwrite and delete history on both shards.
        let overwrite_owner = usize::from(kv_shard_index("alpha", SHARD_COUNT).unwrap());
        stores[overwrite_owner]
            .0
            .put(&kv_key("alpha"), b"one-updated")
            .unwrap();
        let gone_owner = usize::from(kv_shard_index("transient", SHARD_COUNT).unwrap());
        stores[gone_owner]
            .0
            .put(&kv_key("transient"), b"temp")
            .unwrap();
        stores[gone_owner].0.delete(&kv_key("transient")).unwrap();
    }

    pub fn expected_live(advanced: bool) -> Vec<(&'static str, &'static [u8])> {
        let mut items: Vec<(&'static str, &'static [u8])> = vec![
            ("alpha", b"one-updated"),
            ("beta", b"two"),
            ("gamma", b"three"),
            ("delta", b""),
            ("bin/item", b"\x00\x01\xfe\xff"),
        ];
        if advanced {
            items.retain(|(name, _)| *name != "beta");
            items[0] = ("alpha", b"one-v2");
            items.push(("zeta", b"six"));
            items.push(("eta", b"seven"));
        }
        items
    }

    pub fn advance(root: &Path) {
        let mut stores = Vec::new();
        for index in 0..SHARD_COUNT {
            let dir = root.join(format!("shard-{index:03}"));
            let mut data = Store::open(dir.join("data")).unwrap();
            let mut sql = Store::open(dir.join("sql")).unwrap();
            kv_shard::bind(&mut data, &mut sql, Some(&shard(index))).unwrap();
            stores.push((data, sql));
        }

        let put = |stores: &[(Store, Store)], name: &str, value: &[u8]| {
            let owner = usize::from(kv_shard_index(name, SHARD_COUNT).unwrap());
            assert!(shard(owner as u16).contains(name));
            stores[owner].0.put(&kv_key(name), value).unwrap();
        };
        let delete = |stores: &[(Store, Store)], name: &str| {
            let owner = usize::from(kv_shard_index(name, SHARD_COUNT).unwrap());
            assert!(shard(owner as u16).contains(name));
            stores[owner].0.delete(&kv_key(name)).unwrap();
        };

        put(&stores, "alpha", b"one-v2");
        delete(&stores, "beta");
        put(&stores, "zeta", b"six");
        put(&stores, "eta", b"seven");
    }

    pub fn check(root: &Path, advanced: bool) {
        let expected = expected_live(advanced);
        for index in 0..SHARD_COUNT {
            let dir = root.join(format!("shard-{index:03}"));
            kv_shard::require_servable(&dir).unwrap();
            let mut data = Store::open(dir.join("data")).unwrap();
            let mut sql = Store::open(dir.join("sql")).unwrap();
            let placement = shard(index);
            kv_shard::bind(&mut data, &mut sql, Some(&placement)).unwrap();
            assert!(sql.scan(None, None, 1).unwrap().is_empty());

            // Verify persisted witness JSON and exact live KV set on this shard.
            let witness = data.get(WITNESS_KEY).unwrap().unwrap();
            let decoded: KvShard = serde_json::from_slice(&witness).unwrap();
            assert!(decoded == placement);

            let mut expected_keys: Vec<(Vec<u8>, Vec<u8>)> = expected
                .iter()
                .filter(|(name, _)| kv_shard_index(name, SHARD_COUNT) == Some(index))
                .map(|(name, value)| (kv_key(name), value.to_vec()))
                .collect();
            expected_keys.push((WITNESS_KEY.to_vec(), witness));
            expected_keys.sort_by(|a, b| a.0.cmp(&b.0));

            let actual = data.scan(None, None, 64).unwrap();
            assert_eq!(actual, expected_keys, "shard {index}");
            assert!(data.get(&kv_key("transient")).unwrap().is_none());
            if advanced {
                assert!(data.get(&kv_key("beta")).unwrap().is_none());
            }
        }
    }
}
