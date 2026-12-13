use super::*;
use crate::Store;

const KEYS: u32 = 600;

fn managed(root: &Path) -> PathBuf {
    let path = root.join("data");
    let store = Store::open(&path).unwrap();
    store.put(b"seed", b"seed").unwrap();
    let digest = store.checkpoint_to(path.join("initial.emda-cp")).unwrap();
    drop(store);
    CheckpointStore::open(&path, path.join("initial.emda-cp"), &digest)
        .unwrap()
        .rollover_managed(path.join("base.emda-cp"))
        .unwrap();
    fs::remove_file(path.join("initial.emda-cp")).unwrap();
    fs::canonicalize(path).unwrap()
}

fn expected(i: u32) -> Option<Vec<u8>> {
    (i % 4 != 0).then(|| format!("v3-{i}").repeat(8).into_bytes())
}

// Three rounds of churn with published runs, then the final round.
fn churn(path: &Path) {
    let store = CheckpointStore::open_managed_with_deltas(path).unwrap();
    // Batches of 100 keep the fixture fast (one sync each); the contents
    // are the same as single writes.
    for round in 0..4 {
        for start in (0..KEYS).step_by(100) {
            let keys: Vec<_> = (start..start + 100).map(|i| format!("k{i:05}")).collect();
            let values: Vec<_> = (start..start + 100)
                .map(|i| format!("v{round}-{i}").repeat(8))
                .collect();
            let ops: Vec<_> = keys
                .iter()
                .zip(&values)
                .enumerate()
                .map(|(n, (key, value))| {
                    if round == 3 && (start + n as u32) % 4 == 0 {
                        crate::BatchOperation::Delete {
                            key: key.as_bytes(),
                        }
                    } else {
                        crate::BatchOperation::Put {
                            key: key.as_bytes(),
                            value: value.as_bytes(),
                        }
                    }
                })
                .collect();
            store.write_batch(&ops).unwrap();
        }
        if round < 3 {
            store.publish_delta().unwrap();
        }
    }
    assert!(store.delta_runs().unwrap() > 0);
}

fn check(store: &CheckpointStore) {
    assert_eq!(store.get(b"seed").unwrap().as_deref(), Some(&b"seed"[..]));
    for i in 0..KEYS {
        assert_eq!(
            store.get(format!("k{i:05}").as_bytes()).unwrap(),
            expected(i),
            "{i}"
        );
    }
}

fn used(store: &CheckpointStore) -> u64 {
    store.log.len().unwrap() + super::super::delta_quota::file_bytes(&store.path, true).unwrap()
}

#[test]
fn reclaim_shrinks_the_store_and_keeps_every_key() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    churn(&path);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let before = used(&store);
    store.set_delta_quota(Some(before * 4)).unwrap();
    let previous = path.with_file_name("data.reclaim");
    let (store, report) = store
        .reclaim_delta(&previous, 0)
        .map_err(|(_, e)| e)
        .unwrap();
    assert!(report.folded_runs > 0);
    assert_eq!(report.live_keys, u64::from(KEYS - KEYS / 4) + 1);
    assert!(report.new_bytes <= report.new_bound_bytes, "{report:?}");
    assert!(report.new_bytes < before / 2, "{report:?} before {before}");
    assert_eq!(used(&store), report.new_bytes);
    assert!(!previous.exists());
    assert!(!marker_path(&path).unwrap().exists());
    check(&store);
    store.put(b"after", b"reclaim").unwrap();
    drop(store);
    assert_eq!(recover_delta_reclaim(&path).unwrap(), ReclaimRecovery::None);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    check(&reopened);
    assert_eq!(
        reopened.get(b"after").unwrap().as_deref(),
        Some(&b"reclaim"[..])
    );
}

#[test]
fn a_quota_without_room_refuses_before_staging_until_the_operator_grants_it() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    churn(&path);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    store.fold_deltas_into_base().unwrap();
    // Folded already; little room for a copy next to the old generation.
    let limit = used(&store) + 1_000;
    store.set_delta_quota(Some(limit)).unwrap();
    let previous = path.with_file_name("data.reclaim");
    let (store, error) = match store.reclaim_delta(&previous, 0) {
        Err((Some(store), error)) => (*store, error),
        other => panic!("{:?}", other.err().map(|e| e.1)),
    };
    assert_eq!(error.kind(), io::ErrorKind::StorageFull, "{error}");
    let short: u64 = error
        .to_string()
        .rsplit_once("short by ")
        .unwrap()
        .1
        .parse()
        .unwrap();
    assert!(!previous.exists() && !marker_path(&path).unwrap().exists());
    assert_eq!(store.delta_quota_status().unwrap().limit, Some(limit));
    check(&store);
    // The explicit grant of exactly the shortfall is enough.
    let (store, report) = store
        .reclaim_delta(&previous, short)
        .map_err(|(_, e)| e)
        .unwrap();
    assert_eq!(report.folded_runs, 0);
    assert!(report.old_bytes + report.new_bound_bytes <= limit + short);
    check(&store);
}

// A snapshot borrows the store, so one cannot be open while `reclaim_delta`
// consumes it; the server drains its leases (shared handles) instead.

#[test]
fn an_unprovable_generation_is_refused_and_nothing_is_removed() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    churn(&path);
    let previous = path.with_file_name("data.reclaim");
    fs::create_dir(&previous).unwrap();
    fs::copy(path.join("records.log"), previous.join("records.log")).unwrap();
    // A marker whose old and new ids match neither generation.
    let mut marker = Marker {
        source: path.clone(),
        previous: previous.clone(),
        stage: stage_path(&path).unwrap(),
        nonce: [3; 16],
        old: [1; 16],
        new: None,
    };
    marker.write().unwrap();
    marker.new = Some([2; 16]);
    marker.write().unwrap();
    let error = recover_delta_reclaim(&path).unwrap_err();
    assert!(error.to_string().contains("nothing was removed"), "{error}");
    assert!(previous.join("records.log").exists());
    assert!(marker_path(&path).unwrap().exists());
    check(&CheckpointStore::open_managed_with_deltas(&path).unwrap());
}

const POINTS: [(ReclaimPoint, &str); 8] = [
    (ReclaimPoint::Folded, "folded"),
    (ReclaimPoint::MarkerBegun, "marker-begun"),
    (ReclaimPoint::CandidateReady, "candidate-ready"),
    (ReclaimPoint::MarkerReady, "marker-ready"),
    (ReclaimPoint::Exchanged, "exchanged"),
    (ReclaimPoint::Verified, "verified"),
    (ReclaimPoint::RemovalStarted, "removal-started"),
    (ReclaimPoint::Removed, "removed"),
];

// SIGKILL at every reclaim point. The running OS keeps its caches, so this
// is process termination, not power loss.
#[test]
fn sigkill_at_every_reclaim_point_recovers_one_exact_generation() {
    const CHILD: &str = "EMDA_RECLAIM_SIGKILL_CHILD";
    if let Ok(spec) = std::env::var(CHILD) {
        let (path, name) = spec.split_once('|').unwrap();
        let path = PathBuf::from(path);
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        let previous = path.with_file_name("data.reclaim");
        let _ = store.reclaim_delta_with(&previous, 0, |point| {
            if POINTS.iter().any(|(p, n)| *p == point && *n == name) {
                let _ = std::process::Command::new("kill")
                    .args(["-KILL", &std::process::id().to_string()])
                    .status();
                std::thread::sleep(std::time::Duration::from_secs(60));
            }
            Ok(())
        });
        std::process::exit(3);
    }
    let mut outcomes = Vec::new();
    for (_, name) in POINTS {
        let root = tempfile::tempdir().unwrap();
        let path = managed(root.path());
        churn(&path);
        let status = std::process::Command::new(std::env::current_exe().unwrap())
            .args([
                "--exact",
                "checkpoint_store::delta_reclaim::tests::sigkill_at_every_reclaim_point_recovers_one_exact_generation",
                "--test-threads=1",
            ])
            .env(CHILD, format!("{}|{name}", path.display()))
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .status()
            .unwrap();
        assert!(
            !status.success() && status.code() != Some(3),
            "{name}: {status:?}"
        );
        let recovery = crate::test_support::retry_lock(|| recover_delta_reclaim(&path)).unwrap();
        let previous = path.with_file_name("data.reclaim");
        assert!(!previous.exists(), "{name}");
        assert!(!marker_path(&path).unwrap().exists(), "{name}");
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        check(&store);
        outcomes.push((name, recovery));
    }
    eprintln!("reclaim sigkill recoveries: {outcomes:?}");
    use ReclaimRecovery::*;
    let expected = [
        None, RolledBack, RolledBack, RolledBack, Completed, Completed, Completed, Completed,
    ];
    assert_eq!(outcomes.iter().map(|o| o.1).collect::<Vec<_>>(), expected);
}

fn refusal_shortfall(error: &io::Error) -> u64 {
    assert_eq!(error.kind(), io::ErrorKind::StorageFull, "{error}");
    error
        .to_string()
        .rsplit_once("short by ")
        .unwrap()
        .1
        .parse()
        .unwrap()
}

fn refused(result: ReclaimResult) -> (CheckpointStore, io::Error) {
    match result {
        Err((Some(store), error)) => (*store, error),
        Err((None, error)) => panic!("staged before refusing: {error}"),
        Ok(_) => panic!("reclaim was admitted"),
    }
}

#[test]
fn the_exact_bound_is_admitted_and_one_byte_less_is_refused_before_staging() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    churn(&path);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    store.fold_deltas_into_base().unwrap();
    let limit = used(&store);
    store.set_delta_quota(Some(limit)).unwrap();
    let previous = path.with_file_name("data.reclaim");
    let (store, error) = refused(store.reclaim_delta(&previous, 0));
    let short = refusal_shortfall(&error);
    let (store, error) = refused(store.reclaim_delta(&previous, short - 1));
    assert_eq!(refusal_shortfall(&error), 1);
    for path in [
        &previous,
        &stage_path(&path).unwrap(),
        &marker_path(&path).unwrap(),
    ] {
        assert!(!path.exists(), "{}", path.display());
    }
    let (store, report) = store
        .reclaim_delta(&previous, short)
        .map_err(|(_, e)| e)
        .unwrap();
    assert_eq!(report.old_bytes + report.new_bound_bytes, limit + short);
    check(&store);
}

#[test]
fn unowned_stages_are_counted_and_never_touched() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    churn(&path);
    let foreign = path.with_file_name(".emda-stage-v1-d-ABCDEFGHIJKLMNOP.data");
    fs::create_dir(&foreign).unwrap();
    fs::write(foreign.join("payload"), vec![7_u8; 50_000]).unwrap();
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    store.fold_deltas_into_base().unwrap();
    store.set_delta_quota(Some(used(&store))).unwrap();
    let previous = path.with_file_name("data.reclaim");
    let (store, error) = refused(store.reclaim_delta(&previous, 0));
    assert!(
        error.to_string().contains("unowned stages 50000"),
        "{error}"
    );
    let short = refusal_shortfall(&error);
    store
        .reclaim_delta(&previous, short)
        .map_err(|(_, e)| e)
        .unwrap();
    assert_eq!(fs::read(foreign.join("payload")).unwrap().len(), 50_000);
}

#[test]
fn a_stage_without_this_reclaims_owner_is_refused_and_kept() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    churn(&path);
    let stage = stage_path(&path).unwrap();
    fs::create_dir(&stage).unwrap();
    fs::write(stage.join("someone-elses"), b"data").unwrap();
    let old = log_id(&path).unwrap();
    Marker {
        source: path.clone(),
        previous: path.with_file_name("data.reclaim"),
        stage: stage.clone(),
        nonce: [9; 16],
        old,
        new: None,
    }
    .write()
    .unwrap();
    let error = recover_delta_reclaim(&path).unwrap_err();
    assert!(error.to_string().contains("not owned"), "{error}");
    assert!(stage.join("someone-elses").exists());
    assert!(marker_path(&path).unwrap().exists());
}

// SIGKILL while the copy is being written into the owned stage: recovery
// removes exactly that stage and keeps the store.
#[test]
fn sigkill_while_the_copy_is_staged_removes_only_the_owned_stage() {
    const CHILD: &str = "EMDA_RECLAIM_STAGE_KILL_CHILD";
    if let Ok(path) = std::env::var(CHILD) {
        let path = PathBuf::from(path);
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        let stage = stage_path(&path).unwrap();
        let previous = path.with_file_name("data.reclaim");
        let _ = store.reclaim_delta_with(&previous, 0, |point| {
            if point == ReclaimPoint::MarkerBegun {
                let stage = stage.clone();
                std::thread::spawn(move || {
                    loop {
                        let staged =
                            fs::read_dir(&stage)
                                .into_iter()
                                .flatten()
                                .flatten()
                                .any(|e| {
                                    fs::metadata(e.path().join("records.log"))
                                        .is_ok_and(|m| m.len() > 64 * 1024)
                                });
                        if staged {
                            let _ = std::process::Command::new("kill")
                                .args(["-KILL", &std::process::id().to_string()])
                                .status();
                        }
                        std::thread::sleep(std::time::Duration::from_micros(200));
                    }
                });
            }
            Ok(())
        });
        std::process::exit(3);
    }
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    {
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        for start in (0..40_000u32).step_by(1_000) {
            let keys: Vec<_> = (start..start + 1_000)
                .map(|i| format!("big{i:06}").into_bytes())
                .collect();
            let value = vec![5_u8; 400];
            let ops: Vec<_> = keys
                .iter()
                .map(|key| crate::BatchOperation::Put { key, value: &value })
                .collect();
            store.write_batch(&ops).unwrap();
        }
        for i in 0..KEYS {
            store
                .put(
                    format!("k{i:05}").as_bytes(),
                    expected(i).as_deref().unwrap_or(b"x"),
                )
                .unwrap();
            if expected(i).is_none() {
                store.delete(format!("k{i:05}").as_bytes()).unwrap();
            }
        }
    }
    let status = std::process::Command::new(std::env::current_exe().unwrap())
        .args([
            "--exact",
            "checkpoint_store::delta_reclaim::tests::sigkill_while_the_copy_is_staged_removes_only_the_owned_stage",
            "--test-threads=1",
        ])
        .env(CHILD, &path)
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status()
        .unwrap();
    assert!(!status.success() && status.code() != Some(3), "{status:?}");
    let stage = stage_path(&path).unwrap();
    let staged: u64 = crate::staging::tree_bytes(&stage).unwrap();
    assert!(
        staged > 64 * 1024,
        "killed while staging, {staged} bytes staged"
    );
    assert_eq!(
        crate::test_support::retry_lock(|| recover_delta_reclaim(&path)).unwrap(),
        ReclaimRecovery::RolledBack
    );
    assert!(!stage.exists() && !marker_path(&path).unwrap().exists());
    assert!(!path.with_file_name("data.reclaim").exists());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    check(&store);
    assert_eq!(store.get(b"big039999").unwrap().unwrap(), vec![5_u8; 400]);
    eprintln!("stage kill: {staged} bytes staged before SIGKILL, rolled back");
}

#[test]
fn stage_created_after_preflight_is_never_removed() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let previous = path.with_file_name("data.reclaim");
    let stage = stage_path(&path).unwrap();
    let foreign = stage.join("unrelated");
    let (_, error) = refused(store.reclaim_delta_with(&previous, 0, |point| {
        if point == ReclaimPoint::Folded {
            fs::create_dir(&stage)?;
            fs::write(&foreign, b"keep")?;
        }
        Ok(())
    }));
    assert_eq!(error.kind(), io::ErrorKind::AlreadyExists);
    assert_eq!(fs::read(&foreign).unwrap(), b"keep");
    assert!(!marker_path(&path).unwrap().exists());
}

#[test]
fn rollback_preserves_an_unrelated_sibling_created_after_preflight() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let previous = path.with_file_name("data.reclaim");
    let foreign = previous.join("unrelated");
    let result = store.reclaim_delta_with(&previous, 0, |point| {
        if point == ReclaimPoint::MarkerBegun {
            fs::create_dir(&previous)?;
            fs::write(&foreign, b"keep")?;
        }
        Ok(())
    });
    assert!(result.is_err());
    drop(result);
    let recovery = recover_delta_reclaim(&path);
    assert_eq!(fs::read(&foreign).unwrap(), b"keep");
    assert!(recovery.is_err());
    assert!(marker_path(&path).unwrap().exists());
}

#[test]
fn a_foreign_owner_temporary_or_symlink_does_not_authorize_cleanup() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let marker = Marker {
        old: log_id(&path).unwrap(),
        previous: path.with_file_name("data.reclaim"),
        stage: stage_path(&path).unwrap(),
        source: path.clone(),
        nonce: [5; 16],
        new: None,
    };
    marker.write().unwrap();
    fs::create_dir(&marker.stage).unwrap();
    let temporary = marker.stage.join("reclaim.owner.tmp");
    fs::write(&temporary, b"unrelated").unwrap();
    assert!(recover_delta_reclaim(&path).is_err());
    assert_eq!(fs::read(&temporary).unwrap(), b"unrelated");
    fs::remove_file(&temporary).unwrap();
    let owner = marker.stage.join(STAGE_OWNER);
    let outside = root.path().join("outside");
    fs::write(&outside, hex(&marker.nonce)).unwrap();
    std::os::unix::fs::symlink(&outside, &owner).unwrap();
    assert!(recover_delta_reclaim(&path).is_err());
    assert!(owner.is_symlink());
    fs::remove_file(owner).unwrap();
    fs::write(&temporary, &hex(&marker.nonce)[..7]).unwrap();
    assert_eq!(
        recover_delta_reclaim(&path).unwrap(),
        ReclaimRecovery::RolledBack
    );
    assert!(!marker.stage.exists());
}

#[test]
fn malformed_marker_fields_do_not_authorize_cleanup_or_panic() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let marker = Marker {
        old: log_id(&path).unwrap(),
        previous: path.with_file_name("data.reclaim"),
        stage: stage_path(&path).unwrap(),
        source: path.clone(),
        nonce: [5; 16],
        new: None,
    };
    let encoded = marker.encode();
    for body in [
        encoded.replace(&hex(&marker.nonce), &format!("fë{}", "0".repeat(29))),
        encoded.replace("data.reclaim-stage", "other"),
        format!("{encoded}other=extra\n"),
        encoded.replace("data.reclaim\n", "data\n"),
    ] {
        assert!(Marker::decode(&body).is_err());
    }
}

#[test]
fn measured_record_sizes_match_materialized_values_across_fold_and_overlay() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    churn(&path);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let threshold = crate::checkpoint::inline_threshold();
    for fold in [false, true] {
        if fold {
            store.fold_deltas_into_base().unwrap();
            store.delete(b"seed").unwrap();
        }
        for len in [0, threshold, threshold + 1] {
            store
                .put(format!("size-{len}").as_bytes(), &vec![1; len])
                .unwrap();
        }
        let rows = store.scan(None, None, 1024).unwrap();
        let mut expected = (0u64, 0u64, 0u64, 0u64);
        for (key, value) in rows {
            expected.0 += 1;
            expected.1 += (HEADER_SIZE + key.len() + value.len() + CHECKSUM_SIZE) as u64;
            expected.2 += key.len() as u64;
            if value.len() <= threshold {
                expected.3 += value.len() as u64;
            }
        }
        assert_eq!(store.live_record_bytes().unwrap(), expected);
    }
}

#[test]
fn sizing_without_value_reads_still_refuses_a_damaged_source_before_exchange() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let value = b"unique-overlay-value-to-corrupt";
    store.put(b"live", value).unwrap();
    let log = path.join("records.log");
    let selection = path.join("checkpoint.selection");
    let original = fs::read(&selection).unwrap();
    let mut bytes = fs::read(&log).unwrap();
    let pos = bytes.windows(value.len()).position(|w| w == value).unwrap();
    bytes[pos] ^= 1;
    use std::io::{Seek, SeekFrom};
    let mut file = fs::OpenOptions::new().write(true).open(&log).unwrap();
    file.seek(SeekFrom::Start(pos as u64)).unwrap();
    file.write_all(&bytes[pos..pos + 1]).unwrap();
    file.sync_all().unwrap();
    drop(file);
    assert_eq!(store.live_record_bytes().unwrap().0, 2);
    let previous = path.with_file_name("data.reclaim");
    let error = store
        .reclaim_delta(&previous, 0)
        .err()
        .expect("a damaged log must not be published")
        .1;
    assert_eq!(error.kind(), io::ErrorKind::InvalidData, "{error}");
    assert_eq!(fs::read(&log).unwrap(), bytes);
    assert_eq!(fs::read(&selection).unwrap(), original);
    assert!(!previous.exists());
}

#[test]
fn base_sizing_matches_runs_fold_and_reopen_with_inline_boundaries() {
    for inline in [false, true] {
        let root = tempfile::tempdir().unwrap();
        let path = managed(root.path());
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        store.set_delta_reclaim_reserve(true).unwrap();
        store.set_delta_inline_values(inline).unwrap();
        let threshold = crate::checkpoint::inline_threshold();
        store.delete(b"seed").unwrap();
        for (key, len) in [(b"a", 0), (b"b", threshold), (b"c", threshold + 1)] {
            store.put(key, &vec![42; len]).unwrap();
        }
        let expected = (
            3,
            (3 * (HEADER_SIZE + 1 + CHECKSUM_SIZE) + 2 * threshold + 1) as u64,
            3,
            threshold as u64,
        );
        assert_eq!(store.live_record_bytes().unwrap(), expected);
        store.publish_delta().unwrap();
        assert_eq!(store.live_record_bytes().unwrap(), expected);
        store.fold_deltas_into_base().unwrap();
        assert_eq!(store.live_record_bytes().unwrap(), expected);
        drop(store);
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        let state = store.read().unwrap();
        assert!(state.view.deltas.is_empty() && state.view.overlay.is_empty());
        drop(state);
        assert_eq!(store.live_record_bytes().unwrap(), expected);
    }
}

#[test]
fn base_sizing_reuses_verified_totals_but_copy_rejects_later_damage() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    store.set_checkpoint_block_cache_limit(0).unwrap();
    let selection = fs::read(path.join("checkpoint.selection")).unwrap();
    let log = fs::read(path.join("records.log")).unwrap();
    let base = path.join("base.emda-cp");
    let original = fs::read(&base).unwrap();
    let mut damaged = original.clone();
    let offset = damaged.windows(4).position(|w| w == b"seed").unwrap();
    damaged[offset] ^= 1;
    fs::write(&base, &damaged).unwrap();
    assert_eq!(store.live_record_bytes().unwrap().0, 1);
    let previous = path.with_file_name("data.reclaim");
    let (returned, error) = store
        .reclaim_delta(&previous, 0)
        .err()
        .expect("damaged base");
    assert!(returned.is_none());
    assert_eq!(error.kind(), io::ErrorKind::InvalidData, "{error}");
    assert_eq!(
        recover_delta_reclaim(&path).unwrap(),
        ReclaimRecovery::RolledBack
    );
    assert_eq!(fs::read(&base).unwrap(), damaged);
    assert_eq!(
        fs::read(path.join("checkpoint.selection")).unwrap(),
        selection
    );
    assert_eq!(fs::read(path.join("records.log")).unwrap(), log);
    assert!(!previous.exists());
    assert!(CheckpointStore::open_managed_with_deltas(&path).is_err());
    fs::write(&base, original).unwrap();
    let restored = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(
        restored.get(b"seed").unwrap().as_deref(),
        Some(&b"seed"[..])
    );
}

#[test]
fn reclaim_rejects_damaged_log_at_end_of_group_even_with_verified_inline_values() {
    use std::os::unix::fs::FileExt;

    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    store.set_delta_inline_values(true).unwrap();
    for i in 0..65_u8 {
        store.put(&[i], &[i; 64]).unwrap();
    }
    let previous = path.with_file_name("data.reclaim");
    let (store, _) = store
        .reclaim_delta(&previous, 0)
        .map_err(|(_, e)| e)
        .unwrap();
    let loc = store.read().unwrap().view.location(&[63]).unwrap().unwrap();
    let selection = fs::read(path.join("checkpoint.selection")).unwrap();
    let log = path.join("records.log");
    let file = fs::OpenOptions::new().write(true).open(&log).unwrap();
    file.write_all_at(&[0xff], loc.offset + 63).unwrap();
    file.sync_all().unwrap();
    drop(file);
    // The base can still serve the original inline bytes. The copy must
    // independently read and authenticate the last value in the window.
    assert_eq!(store.get(&[63]).unwrap().unwrap(), vec![63; 64]);
    let damaged = fs::read(&log).unwrap();
    let (returned, error) = store
        .reclaim_delta(&previous, 0)
        .err()
        .expect("damaged log");
    assert!(returned.is_none());
    assert_eq!(error.kind(), io::ErrorKind::InvalidData, "{error}");
    assert_eq!(
        recover_delta_reclaim(&path).unwrap(),
        ReclaimRecovery::RolledBack
    );
    assert_eq!(fs::read(&log).unwrap(), damaged);
    assert_eq!(
        fs::read(path.join("checkpoint.selection")).unwrap(),
        selection
    );
    assert!(!previous.exists());
}
