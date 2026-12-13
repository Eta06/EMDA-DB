//! Release-candidate durability checks covering cross-platform crash matrices
//! and mixed KV/document/SQL economy SIGKILL + reclaim recovery.

use database_engine::sql::{SqlDatabase, SqlLimits, SqlOutcome, SqlValue};
use database_engine::{
    BatchOperation as Op, CheckpointStore, CollectionSchema, DocumentDatabase, IndexBound,
    IndexDefinition, IndexQuery, IndexValue, ReclaimRecovery, Store, recover_delta_reclaim,
};
use serde_json::json;
use std::collections::BTreeSet;
use std::fs::{self, OpenOptions};
use std::io::{self, BufRead, BufReader, ErrorKind, Write};
use std::os::unix::process::ExitStatusExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::Arc;
use std::time::{Duration, Instant};

mod support;
use support::retry_lock;

const ENV_CHILD: &str = "EMDA_RC_ECONOMY_CHILD";
const ENV_STORE: &str = "EMDA_RC_ECONOMY_STORE";
const ENV_START_ROUND: &str = "EMDA_RC_ECONOMY_START_ROUND";

const V2_EMPTY_LOG: &[u8] = include_bytes!("fixtures/v2-empty-records.log");
const V2_EMPTY_STATE: &[u8] = include_bytes!("fixtures/v2-empty-commit.state");
const MATRIX_KEYS: &[&[u8]] = &[b"a", b"b", b"c", b"safe"];

fn kv_key(round: u64) -> Vec<u8> {
    format!("kv:{round:06}").into_bytes()
}

fn kv_val(round: u64) -> Vec<u8> {
    format!("kv-val-{round:06}-{}", "x".repeat(64)).into_bytes()
}

fn doc_id(round: u64) -> String {
    format!("doc-{round:06}")
}

fn doc_receipt_key(round: u64) -> Vec<u8> {
    format!("doc-receipt:{round:06}").into_bytes()
}

fn sql_tag(round: u64) -> String {
    format!("sql-round-{round:06}")
}

fn init_managed_economy(path: PathBuf) -> PathBuf {
    let store = Store::open(&path).unwrap();
    store.put(b"seed", b"baseline").unwrap();
    let digest = store.checkpoint_to(path.join("initial.emda-cp")).unwrap();
    drop(store);
    CheckpointStore::open(&path, path.join("initial.emda-cp"), &digest)
        .unwrap()
        .rollover_managed(path.join("base.emda-cp"))
        .unwrap();
    fs::remove_file(path.join("initial.emda-cp")).unwrap();
    let canonical = fs::canonicalize(&path).unwrap();

    let store = CheckpointStore::open_managed_with_deltas(&canonical).unwrap();
    let docs = DocumentDatabase::with_checkpoint_store(&store);
    docs.create_collection("items", CollectionSchema::default())
        .unwrap();
    docs.create_index(
        "items",
        IndexDefinition {
            name: "seq".into(),
            fields: vec![vec!["seq".into()]],
            unique: true,
            partial: None,
        },
    )
    .unwrap();
    let sql = SqlDatabase::with_isolated_checkpoint_store(&store, SqlLimits::default()).unwrap();
    sql.execute(
        "CREATE TABLE ledger (id INTEGER PRIMARY KEY, rev INTEGER NOT NULL, tag TEXT NOT NULL)",
        &[],
    )
    .unwrap();
    canonical
}

fn run_economy_round(
    store: &CheckpointStore,
    docs: &DocumentDatabase<'_>,
    sql: &SqlDatabase<'_>,
    round: u64,
) {
    let k = kv_key(round);
    let v = kv_val(round);
    let mut ops = vec![
        Op::Put { key: &k, value: &v },
        Op::Put {
            key: b"kv:hot",
            value: &v,
        },
    ];
    let retired = (round > 6 && round % 3 == 0).then(|| kv_key(round - 6));
    if let Some(ref old) = retired {
        ops.push(Op::Delete { key: old });
    }
    store.write_batch(&ops).unwrap();

    let id = doc_id(round);
    let receipt = doc_receipt_key(round);
    docs.transaction(|tx| {
        tx.insert(
            "items",
            &id,
            &json!({ "seq": round, "tag": format!("item-{round}") }),
        )?;
        tx.put_raw(&receipt, id.as_bytes())
    })
    .unwrap();

    let id0 = (round * 2) as i64;
    let id1 = (round * 2 + 1) as i64;
    let rev = round as i64;
    let tag = sql_tag(round);
    sql.execute(
        "INSERT INTO ledger (id, rev, tag) VALUES (?, ?, ?), (?, ?, ?)",
        &[
            SqlValue::Integer(id0),
            SqlValue::Integer(rev),
            SqlValue::Text(tag.clone()),
            SqlValue::Integer(id1),
            SqlValue::Integer(rev),
            SqlValue::Text(tag),
        ],
    )
    .unwrap();

    if round.is_multiple_of(4) {
        store.publish_delta().unwrap();
        loop {
            match store.run_delta_maintenance().unwrap() {
                database_engine::MaintenanceOutcome::Idle => break,
                database_engine::MaintenanceOutcome::Stale => continue,
                _ => {}
            }
        }
    }
}

fn economy_child(store_dir: &Path, start_round: u64, ack_count: u64) -> ! {
    let store =
        Arc::new(retry_lock(|| CheckpointStore::open_managed_with_deltas(store_dir)).unwrap());
    store.set_delta_quota(Some(32 << 20)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    let _worker = CheckpointStore::start_delta_maintenance_worker(&store).unwrap();
    let docs = DocumentDatabase::with_checkpoint_store(&store);
    let sql = SqlDatabase::with_isolated_checkpoint_store(&store, SqlLimits::default()).unwrap();

    let mut out = io::stdout().lock();
    for round in start_round..start_round + ack_count {
        run_economy_round(&store, &docs, &sql, round);
        writeln!(out, "ACK {round}").unwrap();
        out.flush().unwrap();
    }
    // Bound the unacknowledged suffix even if the parent is descheduled.
    run_economy_round(&store, &docs, &sql, start_round + ack_count);
    std::thread::sleep(Duration::from_secs(45));
    panic!("parent failed to stop the writer");
}

fn open_economy_after_crash(path: &Path) -> CheckpointStore {
    let recovery = retry_lock(|| recover_delta_reclaim(path)).unwrap();
    assert_eq!(recovery, ReclaimRecovery::None);
    match retry_lock(|| CheckpointStore::open_managed_with_deltas(path)) {
        Ok(store) => store,
        Err(err)
            if err.kind() == ErrorKind::InvalidData
                && err.to_string().contains("incomplete log record") =>
        {
            let trimmed = Store::discard_incomplete_tail(path)
                .unwrap()
                .expect("incomplete record error implies a non-empty tail");
            assert!(trimmed > 0);
            CheckpointStore::open_managed_with_deltas(path).unwrap()
        }
        Err(err) => panic!("unexpected open failure after SIGKILL: {err}"),
    }
}

fn sql_rows(sql: &SqlDatabase<'_>, query: &str, params: &[SqlValue]) -> Vec<Vec<SqlValue>> {
    match sql.execute(query, params).unwrap() {
        SqlOutcome::Rows { rows, .. } => rows,
        other => panic!("expected rows for {query}, got {other:?}"),
    }
}

fn verify_recovered_economy_rounds(
    store: &CheckpointStore,
    acked_rounds: &BTreeSet<u64>,
    kv_batches_applied: &mut BTreeSet<u64>,
    in_flight_round: u64,
) {
    assert_eq!(
        store.get(b"seed").unwrap().as_deref(),
        Some(&b"baseline"[..])
    );
    let docs = DocumentDatabase::with_checkpoint_store(store);
    let sql = SqlDatabase::with_isolated_checkpoint_store(store, SqlLimits::default()).unwrap();

    let in_flight_kv = store.get(&kv_key(in_flight_round)).unwrap();
    if let Some(ref kv) = in_flight_kv {
        assert_eq!(
            kv,
            &kv_val(in_flight_round),
            "in-flight KV must not be torn"
        );
        kv_batches_applied.insert(in_flight_round);
    }

    for &r in acked_rounds {
        let deleted = kv_batches_applied.contains(&(r + 6)) && (r + 6).is_multiple_of(3);
        let observed_kv = store.get(&kv_key(r)).unwrap();
        if deleted {
            assert_eq!(observed_kv, None, "deleted round {r} must stay deleted");
        } else {
            assert_eq!(
                observed_kv.as_deref(),
                Some(kv_val(r).as_slice()),
                "acknowledged KV round {r}"
            );
        }

        let id = doc_id(r);
        let doc = docs.get("items", &id).unwrap();
        assert_eq!(
            doc.as_ref()
                .and_then(|d| d.get("seq"))
                .and_then(|v| v.as_u64()),
            Some(r),
            "acknowledged doc {id}"
        );
        assert_eq!(
            store.get(&doc_receipt_key(r)).unwrap().as_deref(),
            Some(id.as_bytes()),
            "acknowledged doc receipt {r}"
        );
        let bound = IndexBound {
            value: IndexValue::Integer(r as i64),
            inclusive: true,
        };
        let indexed = docs
            .query_index(
                "items",
                "seq",
                &IndexQuery {
                    lower: Some(bound.clone()),
                    upper: Some(bound),
                    limit: 10,
                    ..IndexQuery::default()
                },
            )
            .unwrap();
        assert_eq!(indexed.documents.len(), 1, "index entry for round {r}");
        assert_eq!(indexed.documents[0].id, id);

        let id0 = (r * 2) as i64;
        let id1 = (r * 2 + 1) as i64;
        let rows = sql_rows(
            &sql,
            "SELECT id, rev, tag FROM ledger WHERE id >= ? AND id <= ? ORDER BY id",
            &[SqlValue::Integer(id0), SqlValue::Integer(id1)],
        );
        assert_eq!(
            rows,
            vec![
                vec![
                    SqlValue::Integer(id0),
                    SqlValue::Integer(r as i64),
                    SqlValue::Text(sql_tag(r)),
                ],
                vec![
                    SqlValue::Integer(id1),
                    SqlValue::Integer(r as i64),
                    SqlValue::Text(sql_tag(r)),
                ],
            ],
            "acknowledged SQL round {r}"
        );
    }

    // Check the single potentially in-flight round: each model's operation must be
    // atomic (wholly absent or wholly applied), and no later round may exist.
    if let Some(kv) = store.get(&kv_key(in_flight_round)).unwrap() {
        assert_eq!(kv, kv_val(in_flight_round), "in-flight KV must not be torn");
    }

    let doc_present = docs
        .get("items", &doc_id(in_flight_round))
        .unwrap()
        .is_some();
    let receipt_present = store
        .get(&doc_receipt_key(in_flight_round))
        .unwrap()
        .is_some();
    assert_eq!(
        doc_present, receipt_present,
        "document + raw receipt transaction for in-flight round {in_flight_round} must be atomic"
    );

    let inf0 = (in_flight_round * 2) as i64;
    let inf1 = (in_flight_round * 2 + 1) as i64;
    let inf_rows = sql_rows(
        &sql,
        "SELECT id, rev, tag FROM ledger WHERE id >= ? AND id <= ? ORDER BY id",
        &[SqlValue::Integer(inf0), SqlValue::Integer(inf1)],
    );
    assert!(
        inf_rows.is_empty() || inf_rows.len() == 2,
        "multi-row SQL insert for round {in_flight_round} must be atomic: {inf_rows:?}"
    );

    // No round beyond in_flight_round may be visible.
    let future = in_flight_round + 1;
    assert_eq!(store.get(&kv_key(future)).unwrap(), None);
    assert!(docs.get("items", &doc_id(future)).unwrap().is_none());
    let future_rows = sql_rows(
        &sql,
        "SELECT id FROM ledger WHERE id >= ?",
        &[SqlValue::Integer((future * 2) as i64)],
    );
    assert!(
        future_rows.is_empty(),
        "unexpected future SQL rows: {future_rows:?}"
    );
}

#[test]
fn economy_mixed_kv_document_sql_survives_sigkill_and_reclaim() {
    if let Ok(role) = std::env::var(ENV_CHILD) {
        let count = role.parse::<u64>().unwrap();
        let dir = PathBuf::from(std::env::var_os(ENV_STORE).unwrap());
        let start: u64 = std::env::var(ENV_START_ROUND).unwrap().parse().unwrap();
        economy_child(&dir, start, count);
    }

    let root = tempfile::tempdir().unwrap();
    let store_dir = init_managed_economy(root.path().join("economy"));
    let mut acked_rounds = BTreeSet::new();
    let mut kv_batches_applied = BTreeSet::new();
    let mut start_round = 1_u64;

    for wave_acks in [14_usize, 15, 15] {
        let mut child = Command::new(std::env::current_exe().unwrap())
            .args([
                "--exact",
                "economy_mixed_kv_document_sql_survives_sigkill_and_reclaim",
                "--nocapture",
            ])
            .env(ENV_CHILD, wave_acks.to_string())
            .env(ENV_STORE, &store_dir)
            .env(ENV_START_ROUND, start_round.to_string())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit())
            .spawn()
            .unwrap();

        let stdout = child.stdout.take().unwrap();
        let (tx, rx) = std::sync::mpsc::channel();
        let reader = std::thread::spawn(move || {
            for line in BufReader::new(stdout).lines() {
                let Ok(line) = line else { break };
                if let Some(rest) = line.strip_prefix("ACK ") {
                    let round: u64 = rest.trim().parse().unwrap();
                    if tx.send(round).is_err() {
                        break;
                    }
                }
            }
        });

        let deadline = Instant::now() + Duration::from_secs(30);
        let receipts = (0..wave_acks)
            .map(|_| rx.recv_timeout(deadline.saturating_duration_since(Instant::now())))
            .collect::<Result<Vec<_>, _>>();
        let killed = child.kill();
        let status = child.wait().unwrap();
        drop(rx);
        reader.join().unwrap();
        killed.unwrap();
        assert_eq!(status.signal(), Some(9), "expected SIGKILL: {status:?}");
        let wave_max = start_round + wave_acks as u64 - 1;
        let receipts = receipts.expect("economy child stalled before target ACKs");
        assert!(receipts.iter().copied().eq(start_round..=wave_max));
        acked_rounds.extend(receipts.iter().copied());
        kv_batches_applied.extend(receipts);

        let store = open_economy_after_crash(&store_dir);
        let in_flight = wave_max + 1;
        verify_recovered_economy_rounds(&store, &acked_rounds, &mut kv_batches_applied, in_flight);
        drop(store);

        // Advance past the possibly partial in-flight round so every round in
        // `acked_rounds` has an unambiguous model expectation on the next wave.
        start_round = in_flight + 1;
    }

    // Exercise grant-zero delta reclaim and post-reclaim writes on the crash-recovered store.
    let store = open_economy_after_crash(&store_dir);
    store.set_delta_quota(Some(32 << 20)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    let previous = store_dir.with_file_name("economy.reclaim");
    let (store, report) = store
        .reclaim_delta(&previous, 0)
        .map_err(|(_, err)| err)
        .unwrap();
    assert!(report.new_bytes > 0);
    assert!(!previous.exists());

    let post_round = start_round;
    let docs = DocumentDatabase::with_checkpoint_store(&store);
    let sql = SqlDatabase::with_isolated_checkpoint_store(&store, SqlLimits::default()).unwrap();
    run_economy_round(&store, &docs, &sql, post_round);
    acked_rounds.insert(post_round);
    kv_batches_applied.insert(post_round);
    drop(store);

    let reopened = open_economy_after_crash(&store_dir);
    verify_recovered_economy_rounds(
        &reopened,
        &acked_rounds,
        &mut kv_batches_applied,
        post_round + 1,
    );
}

fn install_v2_state(path: &Path, log: &[u8], witness: &[u8]) {
    fs::write(path.join("records.log"), log).unwrap();
    fs::write(path.join("commit.state"), witness).unwrap();
}

fn expected_matrix_values(after: bool) -> Vec<Option<Vec<u8>>> {
    if after {
        vec![
            Some(b"new-a".to_vec()),
            None,
            Some(b"new-c".to_vec()),
            Some(b"guard".to_vec()),
        ]
    } else {
        vec![
            Some(b"old-a".to_vec()),
            Some(b"old-b".to_vec()),
            None,
            Some(b"guard".to_vec()),
        ]
    }
}

#[test]
fn v2_and_economy_crash_and_corruption_matrix() {
    // Part A: Cross-platform V2 atomic-batch prefix x torn-witness matrix.
    let root = tempfile::tempdir().unwrap();
    let source = root.path().join("v2-source");
    fs::create_dir(&source).unwrap();
    install_v2_state(&source, V2_EMPTY_LOG, V2_EMPTY_STATE);

    let store = Store::open(&source).unwrap();
    store.put(b"a", b"old-a").unwrap();
    store.put(b"b", b"old-b").unwrap();
    store.put(b"safe", b"guard").unwrap();
    let checkpoint = root.path().join("checkpoint");
    let digest = store.checkpoint_to(&checkpoint).unwrap();
    let old_log = fs::read(source.join("records.log")).unwrap();
    let old_witness = fs::read(source.join("commit.state")).unwrap();

    store
        .write_batch(&[
            Op::Put {
                key: b"a",
                value: b"new-a",
            },
            Op::Delete { key: b"b" },
            Op::Put {
                key: b"c",
                value: b"new-c",
            },
        ])
        .unwrap();
    let new_log = fs::read(source.join("records.log")).unwrap();
    let new_witness = fs::read(source.join("commit.state")).unwrap();
    drop(store);
    assert_eq!(old_witness.len(), 36);
    assert_eq!(new_witness.len(), 36);
    assert!(new_log.len() > old_log.len() + 20);

    let log_lengths = [
        old_log.len(),
        old_log.len() + 1,
        old_log.len() + 8,
        old_log.len() + 16,
        (old_log.len() + new_log.len()) / 2,
        new_log.len() - 1,
        new_log.len(),
    ];
    let witness_splits = [0_usize, 1, 8, 16, 24, 31, 32, 35, 36];

    let candidate = root.path().join("v2-candidate");
    fs::create_dir(&candidate).unwrap();
    for &len in &log_lengths {
        for &split in &witness_splits {
            let mut torn = old_witness.clone();
            torn[..split].copy_from_slice(&new_witness[..split]);
            let valid_before = len == old_log.len() && torn == old_witness;
            // When `len == new_log.len()` and `torn == old_witness`, open validates
            // and adopts the complete unacknowledged tail.
            let valid_after = len == new_log.len() && (torn == new_witness || torn == old_witness);
            for checkpoint_backed in [false, true] {
                install_v2_state(&candidate, &new_log[..len], &torn);
                let opened: io::Result<Vec<Option<Vec<u8>>>> = if checkpoint_backed {
                    CheckpointStore::open(&candidate, &checkpoint, &digest)
                        .and_then(|s| s.get_many(MATRIX_KEYS))
                } else {
                    Store::open(&candidate).and_then(|s| s.get_many(MATRIX_KEYS))
                };
                if valid_before || valid_after {
                    assert_eq!(opened.unwrap(), expected_matrix_values(valid_after));
                } else {
                    assert_eq!(
                        opened.unwrap_err().kind(),
                        ErrorKind::InvalidData,
                        "len={len} split={split} checkpoint={checkpoint_backed}"
                    );
                    assert_eq!(
                        fs::read(candidate.join("records.log")).unwrap(),
                        new_log[..len]
                    );
                    assert_eq!(fs::read(candidate.join("commit.state")).unwrap(), torn);
                }
            }
        }
    }

    // Part B: Economy (managed-with-deltas) artifact corruption and truncation matrix.
    // The matrix mutates commit.state. Linux defaults to a V3 xattr instead.
    let path = root.path().join("economy");
    fs::create_dir(&path).unwrap();
    install_v2_state(&path, V2_EMPTY_LOG, V2_EMPTY_STATE);
    let econ_dir = init_managed_economy(path);
    {
        let store = CheckpointStore::open_managed_with_deltas(&econ_dir).unwrap();
        let docs = DocumentDatabase::with_checkpoint_store(&store);
        let sql =
            SqlDatabase::with_isolated_checkpoint_store(&store, SqlLimits::default()).unwrap();
        for round in 1..=6 {
            run_economy_round(&store, &docs, &sql, round);
        }
        store.publish_delta().unwrap();
        // Leave an active overlay suffix after the published delta run.
        run_economy_round(&store, &docs, &sql, 7);
    }

    let mut targets: Vec<PathBuf> = fs::read_dir(&econ_dir)
        .unwrap()
        .map(|entry| entry.unwrap().path())
        .filter(|p| {
            p.is_file()
                && p.file_name()
                    .and_then(|n| n.to_str())
                    .is_some_and(|name| name != "store.lock")
        })
        .collect();
    targets.sort();
    assert!(
        targets
            .iter()
            .any(|p| p.extension().is_some_and(|e| e == "emda-cp"))
            && targets
                .iter()
                .any(|p| p.extension().is_some_and(|e| e == "emda-run"))
            && targets
                .iter()
                .any(|p| p.file_name().is_some_and(|n| n == "checkpoint.selection"))
            && targets
                .iter()
                .any(|p| p.file_name().is_some_and(|n| n == "records.log"))
            && targets
                .iter()
                .any(|p| p.file_name().is_some_and(|n| n == "commit.state")),
        "expected full set of economy artifacts: {targets:?}"
    );

    for target in targets {
        let original = fs::read(&target).unwrap();
        assert!(!original.is_empty(), "{}", target.display());
        let name = target.file_name().unwrap().to_string_lossy().into_owned();

        // Single-bit flips at start, middle, and tail.
        for offset in [0_usize, original.len() / 2, original.len() - 1] {
            let mut damaged = original.clone();
            damaged[offset] ^= 0x01;
            fs::write(&target, &damaged).unwrap();
            let err = CheckpointStore::open_managed_with_deltas(&econ_dir)
                .err()
                .unwrap_or_else(|| panic!("corrupted {name} at {offset} must fail closed"));
            let allowed_kind = err.kind() == ErrorKind::InvalidData
                || (name == "records.log" && offset == 0 && err.kind() == ErrorKind::Unsupported);
            assert!(allowed_kind, "{name}@{offset}: {:?}: {err}", err.kind());
            assert_eq!(
                fs::read(&target).unwrap(),
                damaged,
                "failed open must not modify {name}"
            );
        }

        // One-byte truncation.
        OpenOptions::new()
            .write(true)
            .open(&target)
            .unwrap()
            .set_len((original.len() - 1) as u64)
            .unwrap();
        let err = CheckpointStore::open_managed_with_deltas(&econ_dir)
            .err()
            .unwrap_or_else(|| panic!("truncated {name} must fail closed"));
        assert_eq!(err.kind(), ErrorKind::InvalidData, "trunc {name}: {err}");
        assert_eq!(fs::read(&target).unwrap().len(), original.len() - 1);

        // Restore before testing next artifact.
        fs::write(&target, &original).unwrap();
    }

    // After restoring all artifacts, reopening succeeds with all 7 rounds intact.
    let restored = CheckpointStore::open_managed_with_deltas(&econ_dir).unwrap();
    let expected_rounds: BTreeSet<u64> = (1..=7).collect();
    let mut expected_kv = expected_rounds.clone();
    verify_recovered_economy_rounds(&restored, &expected_rounds, &mut expected_kv, 8);
}
