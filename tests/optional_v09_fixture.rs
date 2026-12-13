//! Packed SQL (`EMDASPK1`) and fixed KV shard compatibility fixtures written by v0.9.0.
//! See `tests/fixtures/optional-v09/README.md` for provenance and persistence boundaries.

use sha2::{Digest, Sha256};

#[cfg(any(feature = "packed-sql", feature = "server"))]
#[path = "fixtures/optional-v09/workload.rs"]
mod workload;

const EVENTS_PACK: &[u8] = include_bytes!("fixtures/optional-v09/events.pack");
const PACKED_SQL: [&[u8]; 2] = [
    include_bytes!("fixtures/optional-v09/packed-sql.log"),
    include_bytes!("fixtures/optional-v09/packed-sql.state"),
];
const SHARD0: [&[u8]; 2] = [
    include_bytes!("fixtures/optional-v09/shard0.log"),
    include_bytes!("fixtures/optional-v09/shard0.state"),
];
const SHARD1: [&[u8]; 2] = [
    include_bytes!("fixtures/optional-v09/shard1.log"),
    include_bytes!("fixtures/optional-v09/shard1.state"),
];
const SHARD0_RETIRED: [&[u8]; 2] = [
    include_bytes!("fixtures/optional-v09/shard0-retired.log"),
    include_bytes!("fixtures/optional-v09/shard0-retired.state"),
];

#[cfg(any(feature = "packed-sql", feature = "server"))]
fn install_store(path: &std::path::Path, files: [&[u8]; 2]) {
    std::fs::create_dir_all(path).unwrap();
    std::fs::write(path.join("records.log"), files[0]).unwrap();
    std::fs::write(path.join("commit.state"), files[1]).unwrap();
    std::fs::write(path.join("store.lock"), []).unwrap();
}

#[cfg(any(feature = "packed-sql", feature = "server"))]
fn assert_store_unchanged(path: &std::path::Path, files: [&[u8]; 2]) {
    assert_eq!(std::fs::read(path.join("records.log")).unwrap(), files[0]);
    assert_eq!(std::fs::read(path.join("commit.state")).unwrap(), files[1]);
}

#[cfg(any(feature = "packed-sql", feature = "server"))]
fn log_digest(store: &std::path::Path) -> String {
    format!(
        "{:x}",
        Sha256::digest(std::fs::read(store.join("records.log")).unwrap())
    )
}

#[test]
fn released_bytes_match_archived_digests_and_format_headers() {
    let files: [(&str, &[u8]); 9] = [
        ("events.pack", EVENTS_PACK),
        ("packed-sql.log", PACKED_SQL[0]),
        ("packed-sql.state", PACKED_SQL[1]),
        ("shard0-retired.log", SHARD0_RETIRED[0]),
        ("shard0-retired.state", SHARD0_RETIRED[1]),
        ("shard0.log", SHARD0[0]),
        ("shard0.state", SHARD0[1]),
        ("shard1.log", SHARD1[0]),
        ("shard1.state", SHARD1[1]),
    ];
    let sums: String = files
        .iter()
        .map(|(name, bytes)| format!("{:x}  {name}\n", Sha256::digest(bytes)))
        .collect();
    assert_eq!(sums, include_str!("fixtures/optional-v09/SHA256SUMS"));

    // Packed SQL has a distinct persisted binary format (`EMDASPK1`) bound to a canonical log.
    assert!(EVENTS_PACK.starts_with(b"EMDASPK1"));
    let bound_end = u64::from_le_bytes(EVENTS_PACK[8..16].try_into().unwrap());
    assert_eq!(bound_end, PACKED_SQL[0].len() as u64);
    assert_eq!(
        &EVENTS_PACK[16..48],
        Sha256::digest(PACKED_SQL[0]).as_slice()
    );

    // Fixed KV shards reuse standard `EMDALOG2`/`EMDAWIT2` store files without a separate log magic.
    for [log, state] in [PACKED_SQL, SHARD0, SHARD1, SHARD0_RETIRED] {
        assert!(log.starts_with(b"EMDALOG2"));
        assert!(state.starts_with(b"EMDAWIT2"));
        let boundary = u64::from_le_bytes(state[24..32].try_into().unwrap());
        assert_eq!(boundary, log.len() as u64);
    }
    // Cutover retirement appends the retired witness record directly to the existing shard log.
    assert!(SHARD0_RETIRED[0].starts_with(SHARD0[0]));
    assert!(SHARD0_RETIRED[0].len() > SHARD0[0].len());
}

#[cfg(feature = "packed-sql")]
mod packed_sql {
    use super::*;
    use database_engine::{DocumentDatabase, SqlDatabase, SqlError, SqlOutcome, SqlValue, Store};
    use std::fs;
    use std::io::ErrorKind;
    use std::path::{Path, PathBuf};

    // Canonical log SHA-256 after v0.9.0 ran `workload::packed::advance` on its own files.
    const ADVANCED_PACKED_SQL: &str =
        "b57c1146222f9bce1a4b288c1c9922abf7fc86229a6576c8c72b3dccc42b8c0f";

    fn restore(root: &Path) -> (PathBuf, PathBuf) {
        let root = root.canonicalize().unwrap();
        let store_dir = root.join("packed-sql");
        let pack_path = root.join(workload::packed::PACKED_FILE);
        install_store(&store_dir, PACKED_SQL);
        fs::write(&pack_path, EVENTS_PACK).unwrap();
        (store_dir, pack_path)
    }

    #[test]
    fn reads_and_attaches_released_pack_without_modifying_files() {
        let temp = tempfile::tempdir().unwrap();
        let (store_dir, pack_path) = restore(temp.path());
        workload::packed::check_attached(&store_dir, &pack_path, false);
        assert_store_unchanged(&store_dir, PACKED_SQL);
        assert_eq!(fs::read(&pack_path).unwrap(), EVENTS_PACK);
    }

    #[test]
    fn appends_v09_sql_bytes_overlays_tail_and_rebuilds_pack() {
        let temp = tempfile::tempdir().unwrap();
        let (store_dir, pack_path) = restore(temp.path());

        // Append UPDATE, DELETE, and INSERT on the released v0.9.0 SQL store.
        workload::packed::advance(&store_dir);
        assert_eq!(log_digest(&store_dir), ADVANCED_PACKED_SQL);

        // The released v0.9.0 EMDASPK1 file still attaches and overlays the appended tail.
        workload::packed::check_attached(&store_dir, &pack_path, true);
        assert_eq!(fs::read(&pack_path).unwrap(), EVENTS_PACK);

        // Publishing a fresh packed file over the non-consecutive PKs (1, 3, 4, 10)
        // exercises width-encoded integer PKs and re-attaches cleanly.
        let rebuilt = temp.path().canonicalize().unwrap().join("rebuilt.pack");
        let store = Store::open(&store_dir).unwrap();
        let sql = SqlDatabase::new(DocumentDatabase::new(&store));
        assert!(
            sql.enable_packed_scans(
                workload::packed::PACKED_TABLE,
                &rebuilt,
                workload::packed::PACKED_KEY,
            )
            .unwrap()
        );
        assert_eq!(sql.packed_scan_publication_error(), None);
        assert!(fs::read(&rebuilt).unwrap().starts_with(b"EMDASPK1"));
        drop(store);
        workload::packed::check_attached(&store_dir, &rebuilt, true);

        // Schema evolution invalidates old projection attachment while canonical SQL stays readable.
        let store = Store::open(&store_dir).unwrap();
        let sql = SqlDatabase::new(DocumentDatabase::new(&store));
        sql.execute("ALTER TABLE events RENAME COLUMN tiny TO tiny_v2", &[])
            .unwrap();
        let reopened = SqlDatabase::new(DocumentDatabase::new(&store));
        assert!(
            !reopened
                .attach_packed_scans(
                    workload::packed::PACKED_TABLE,
                    &pack_path,
                    workload::packed::PACKED_KEY,
                    None,
                )
                .unwrap()
        );
        assert_eq!(
            reopened
                .execute("SELECT SUM(tiny_v2) FROM events", &[])
                .unwrap(),
            SqlOutcome::Rows {
                columns: vec!["sum(tiny_v2)".into()],
                rows: vec![vec![SqlValue::Integer(18)]],
            }
        );
    }

    /// Only an intentional format change should fail here. Show that v0.9.0
    /// reads the new bytes, or document the break, before replacing this.
    #[test]
    fn the_same_workload_writes_the_packed_sql_bytes_v09_wrote() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().canonicalize().unwrap();
        workload::packed::write(&root);
        assert_store_unchanged(&root.join("packed-sql"), PACKED_SQL);
        assert_eq!(
            fs::read(root.join(workload::packed::PACKED_FILE)).unwrap(),
            EVENTS_PACK
        );
    }

    #[test]
    fn refuses_wrong_key_damaged_pack_wrong_table_and_mismatched_log() {
        // Wrong authentication key is refused with InvalidData and leaves files untouched.
        {
            let temp = tempfile::tempdir().unwrap();
            let (store_dir, pack_path) = restore(temp.path());
            let store = Store::open(&store_dir).unwrap();
            let sql = SqlDatabase::new(DocumentDatabase::new(&store));
            let err = sql
                .attach_packed_scans(workload::packed::PACKED_TABLE, &pack_path, [99; 32], None)
                .unwrap_err();
            assert!(matches!(err, SqlError::Io(ref io) if io.kind() == ErrorKind::InvalidData));
            assert_store_unchanged(&store_dir, PACKED_SQL);
            assert_eq!(fs::read(&pack_path).unwrap(), EVENTS_PACK);
        }

        // Corrupted magic, body byte, HMAC tag, and truncated pack are all refused.
        for case in ["magic", "body", "tag", "truncated"] {
            let temp = tempfile::tempdir().unwrap();
            let (store_dir, pack_path) = restore(temp.path());
            let mut bytes = EVENTS_PACK.to_vec();
            match case {
                "magic" => bytes[0] ^= 1,
                "body" => {
                    let mid = bytes.len() / 2;
                    bytes[mid] ^= 1;
                }
                "tag" => {
                    let last = bytes.len() - 1;
                    bytes[last] ^= 1;
                }
                _ => {
                    bytes.truncate(bytes.len() - 1);
                }
            }
            fs::write(&pack_path, &bytes).unwrap();
            let store = Store::open(&store_dir).unwrap();
            let sql = SqlDatabase::new(DocumentDatabase::new(&store));
            let err = sql
                .attach_packed_scans(
                    workload::packed::PACKED_TABLE,
                    &pack_path,
                    workload::packed::PACKED_KEY,
                    None,
                )
                .unwrap_err();
            assert!(
                matches!(err, SqlError::Io(ref io) if io.kind() == ErrorKind::InvalidData),
                "case {case}: {err}"
            );
            assert_eq!(fs::read(&pack_path).unwrap(), bytes, "case {case}");
            assert_store_unchanged(&store_dir, PACKED_SQL);
        }

        // Wrong table name does not attach and leaves files untouched.
        {
            let temp = tempfile::tempdir().unwrap();
            let (store_dir, pack_path) = restore(temp.path());
            let store = Store::open(&store_dir).unwrap();
            let sql = SqlDatabase::new(DocumentDatabase::new(&store));
            assert!(
                !sql.attach_packed_scans(
                    "other_table",
                    &pack_path,
                    workload::packed::PACKED_KEY,
                    None,
                )
                .unwrap()
            );
            assert_store_unchanged(&store_dir, PACKED_SQL);
            assert_eq!(fs::read(&pack_path).unwrap(), EVENTS_PACK);
        }

        // Different store with the same table schema does not match the bound log digest.
        {
            let temp = tempfile::tempdir().unwrap();
            let root = temp.path().canonicalize().unwrap();
            let pack_path = root.join(workload::packed::PACKED_FILE);
            fs::write(&pack_path, EVENTS_PACK).unwrap();
            let other = root.join("other-sql");
            let store = Store::open(&other).unwrap();
            let sql = SqlDatabase::new(DocumentDatabase::new(&store));
            sql.execute(
                "CREATE TABLE events (\
                 id INTEGER PRIMARY KEY, active BOOLEAN NOT NULL, tiny INTEGER NOT NULL, \
                 small INTEGER NOT NULL, medium INTEGER NOT NULL, wide INTEGER NOT NULL)",
                &[],
            )
            .unwrap();
            assert!(
                !sql.attach_packed_scans(
                    workload::packed::PACKED_TABLE,
                    &pack_path,
                    workload::packed::PACKED_KEY,
                    None,
                )
                .unwrap()
            );
            assert_eq!(fs::read(&pack_path).unwrap(), EVENTS_PACK);
        }

        // Damaged canonical SQL log is refused without modification.
        {
            let temp = tempfile::tempdir().unwrap();
            let (store_dir, _) = restore(temp.path());
            let log_path = store_dir.join("records.log");
            let mut bytes = PACKED_SQL[0].to_vec();
            let mid = bytes.len() / 2;
            bytes[mid] ^= 1;
            fs::write(&log_path, &bytes).unwrap();
            assert_eq!(
                Store::open(&store_dir).err().unwrap().kind(),
                ErrorKind::InvalidData
            );
            assert_eq!(fs::read(&log_path).unwrap(), bytes);
        }
    }
}

#[cfg(feature = "server")]
mod fixed_kv_shard {
    use super::*;
    use database_engine::Store;
    use database_engine::kv_shard::{self, KvShard, ReshardOptions, ReshardSource};
    use database_engine::remote::kv_shard_index;
    use std::fs;
    use std::io::ErrorKind;
    use std::path::{Path, PathBuf};

    // Data log SHA-256s after v0.9.0 ran `workload::shards::advance` on its own files.
    const ADVANCED_SHARD0: &str =
        "b3de74b6fdc323be92d1359a7503d51cebe7da7d124372ee145f291beb6aea4d";
    const ADVANCED_SHARD1: &str =
        "170698f89ae1574fbcaf682ca09ef0444516d213e6087ed2306e049f9a5e5827";

    fn restore_shards(root: &Path) -> PathBuf {
        let root = root.canonicalize().unwrap();
        for (index, files) in [SHARD0, SHARD1].into_iter().enumerate() {
            let dir = root.join(format!("shard-{index:03}"));
            install_store(&dir.join("data"), files);
            workload::install_empty(&dir.join("sql"));
        }
        root
    }

    #[test]
    fn binds_and_reads_released_shards_without_modifying_files() {
        let temp = tempfile::tempdir().unwrap();
        let root = restore_shards(temp.path());
        workload::shards::check(&root, false);
        assert_store_unchanged(&root.join("shard-000/data"), SHARD0);
        assert_store_unchanged(&root.join("shard-001/data"), SHARD1);
        for index in 0..workload::shards::SHARD_COUNT {
            assert_store_unchanged(
                &root.join(format!("shard-{index:03}/sql")),
                [workload::EMPTY_LOG, workload::EMPTY_STATE],
            );
        }
    }

    #[test]
    fn appends_v09_shard_bytes_and_reshards_into_three_shards() {
        let temp = tempfile::tempdir().unwrap();
        let root = restore_shards(temp.path());

        // Append KV updates/deletes/inserts to the released v0.9.0 shards.
        workload::shards::advance(&root);
        workload::shards::check(&root, true);
        assert_eq!(log_digest(&root.join("shard-000/data")), ADVANCED_SHARD0);
        assert_eq!(log_digest(&root.join("shard-001/data")), ADVANCED_SHARD1);

        // Reshard the 2-shard v0.9.0 layout into a 3-shard replacement layout.
        let destination = root.join("resharded");
        let options = ReshardOptions {
            source_layout: workload::shards::LAYOUT.into(),
            destination_layout: "events-v2".into(),
            destination_shards: 3,
            max_log_bytes_per_shard: 65_536,
            max_live_keys_per_shard: 100,
            max_live_key_bytes_per_shard: 65_536,
        };
        let sources = (0..workload::shards::SHARD_COUNT)
            .map(|index| ReshardSource {
                directory: root.join(format!("shard-{index:03}")),
                key: None,
            })
            .collect();
        let copied = kv_shard::prepare(sources, &destination, &options, None).unwrap();
        let expected = workload::shards::expected_live(true);
        assert_eq!(copied, expected.len() as u64);

        for index in 0..options.destination_shards {
            let dir = destination.join(format!("shard-{index:03}"));
            kv_shard::require_servable(&dir).unwrap();
            let mut data = Store::open(dir.join("data")).unwrap();
            let mut sql = Store::open(dir.join("sql")).unwrap();
            let placement = KvShard {
                layout: "events-v2".into(),
                index,
                count: 3,
            };
            kv_shard::bind(&mut data, &mut sql, Some(&placement)).unwrap();
            assert!(sql.scan(None, None, 1).unwrap().is_empty());
            for (name, value) in &expected {
                let got = data.get(&workload::shards::kv_key(name)).unwrap();
                if kv_shard_index(name, 3) == Some(index) {
                    assert_eq!(got.as_deref(), Some(*value), "shard {index} key {name}");
                } else {
                    assert!(got.is_none(), "unexpected key {name} on shard {index}");
                }
            }
        }
    }

    /// Only an intentional format or witness change should fail here. Show that
    /// v0.9.0 reads the new bytes, or document the break, before replacing this.
    #[test]
    fn the_same_workload_writes_the_shard_bytes_v09_wrote() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().canonicalize().unwrap();
        workload::shards::write(&root);
        assert_store_unchanged(&root.join("shard-000/data"), SHARD0);
        assert_store_unchanged(&root.join("shard-001/data"), SHARD1);
    }

    #[test]
    fn refuses_wrong_binding_retired_witness_fences_and_damaged_files() {
        // 1. Omitting kv_shard config or passing mismatched layout/index/count is refused.
        {
            let temp = tempfile::tempdir().unwrap();
            let root = restore_shards(temp.path());
            let mut data = Store::open(root.join("shard-000/data")).unwrap();
            let mut sql = Store::open(root.join("shard-000/sql")).unwrap();
            assert_eq!(
                kv_shard::bind(&mut data, &mut sql, None)
                    .unwrap_err()
                    .kind(),
                ErrorKind::InvalidInput
            );
            for wrong in [
                KvShard {
                    layout: "other-v1".into(),
                    index: 0,
                    count: 2,
                },
                KvShard {
                    layout: workload::shards::LAYOUT.into(),
                    index: 1,
                    count: 2,
                },
                KvShard {
                    layout: workload::shards::LAYOUT.into(),
                    index: 0,
                    count: 3,
                },
            ] {
                assert_eq!(
                    kv_shard::bind(&mut data, &mut sql, Some(&wrong))
                        .unwrap_err()
                        .kind(),
                    ErrorKind::InvalidInput
                );
            }
            drop(data);
            drop(sql);
            assert_store_unchanged(&root.join("shard-000/data"), SHARD0);
        }

        // 2. Initial binding refuses non-empty data or non-empty sql stores.
        {
            let temp = tempfile::tempdir().unwrap();
            let root = temp.path().canonicalize().unwrap();
            let placement = workload::shards::shard(0);
            for non_empty_sql in [false, true] {
                let dir = root.join(if non_empty_sql {
                    "sql-dirty"
                } else {
                    "data-dirty"
                });
                workload::install_empty(&dir.join("data"));
                workload::install_empty(&dir.join("sql"));
                let mut data = Store::open(dir.join("data")).unwrap();
                let mut sql = Store::open(dir.join("sql")).unwrap();
                if non_empty_sql {
                    sql.put(b"existing", b"v").unwrap();
                } else {
                    data.put(b"Kexisting", b"v").unwrap();
                }
                assert_eq!(
                    kv_shard::bind(&mut data, &mut sql, Some(&placement))
                        .unwrap_err()
                        .kind(),
                    ErrorKind::InvalidInput
                );
                assert!(data.get(workload::shards::WITNESS_KEY).unwrap().is_none());
            }
        }

        // 3. Authentic v0.9.0 retired source shard is refused by `bind` with or without config.
        {
            let temp = tempfile::tempdir().unwrap();
            let root = temp.path().canonicalize().unwrap();
            let data_dir = root.join("retired/data");
            let sql_dir = root.join("retired/sql");
            install_store(&data_dir, SHARD0_RETIRED);
            workload::install_empty(&sql_dir);
            let mut data = Store::open(&data_dir).unwrap();
            let mut sql = Store::open(&sql_dir).unwrap();
            let raw_witness = data.get(workload::shards::WITNESS_KEY).unwrap().unwrap();
            let witness_json: serde_json::Value = serde_json::from_slice(&raw_witness).unwrap();
            assert!(witness_json.get("retired_by").is_some());
            assert_eq!(witness_json["source_index"], 0);
            assert!(
                kv_shard::bind(&mut data, &mut sql, Some(&workload::shards::shard(0))).is_err()
            );
            assert!(kv_shard::bind(&mut data, &mut sql, None).is_err());
            drop(data);
            drop(sql);
            assert_store_unchanged(&data_dir, SHARD0_RETIRED);
        }

        // 4. Cutover fence files block serving via `require_servable`.
        for marker in ["reshard-cutover-pending", "reshard-checkpoints.json"] {
            let temp = tempfile::tempdir().unwrap();
            let root = restore_shards(temp.path());
            let shard0 = root.join("shard-000");
            fs::write(shard0.join(marker), b"{}").unwrap();
            assert_eq!(
                kv_shard::require_servable(&shard0).unwrap_err().kind(),
                ErrorKind::InvalidInput,
                "marker {marker}"
            );
            assert_store_unchanged(&shard0.join("data"), SHARD0);
        }

        // 5. `kv_shard::prepare` refuses non-empty sql or a misplaced key on a source shard.
        for kind in ["non-empty-sql", "misplaced-key"] {
            let temp = tempfile::tempdir().unwrap();
            let root = restore_shards(temp.path());
            if kind == "non-empty-sql" {
                let sql = Store::open(root.join("shard-000/sql")).unwrap();
                sql.put(b"bad", b"sql").unwrap();
            } else {
                let wrong_key = (0..100)
                    .map(|n| format!("k{n}"))
                    .find(|k| kv_shard_index(k, 2) == Some(1))
                    .unwrap();
                let data = Store::open(root.join("shard-000/data")).unwrap();
                data.put(&workload::shards::kv_key(&wrong_key), b"oops")
                    .unwrap();
            }
            let options = ReshardOptions {
                source_layout: workload::shards::LAYOUT.into(),
                destination_layout: "events-v2".into(),
                destination_shards: 3,
                max_log_bytes_per_shard: 65_536,
                max_live_keys_per_shard: 100,
                max_live_key_bytes_per_shard: 65_536,
            };
            let sources = (0..workload::shards::SHARD_COUNT)
                .map(|index| ReshardSource {
                    directory: root.join(format!("shard-{index:03}")),
                    key: None,
                })
                .collect();
            let dest = root.join("bad-reshard");
            assert_eq!(
                kv_shard::prepare(sources, &dest, &options, None)
                    .unwrap_err()
                    .kind(),
                ErrorKind::InvalidInput,
                "case {kind}"
            );
            assert!(!dest.exists(), "case {kind}");
        }

        // 6. Damaged shard log is refused without modification.
        {
            let temp = tempfile::tempdir().unwrap();
            let root = restore_shards(temp.path());
            let log_path = root.join("shard-000/data/records.log");
            let mut bytes = SHARD0[0].to_vec();
            let mid = bytes.len() / 2;
            bytes[mid] ^= 1;
            fs::write(&log_path, &bytes).unwrap();
            assert_eq!(
                Store::open(root.join("shard-000/data"))
                    .err()
                    .unwrap()
                    .kind(),
                ErrorKind::InvalidData
            );
            assert_eq!(fs::read(&log_path).unwrap(), bytes);
        }
    }
}
