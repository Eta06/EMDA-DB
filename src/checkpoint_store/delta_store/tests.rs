use super::*;
use crate::{BatchOperation, Store};
use std::path::{Path, PathBuf};

fn managed(root: &Path, count: u64) -> PathBuf {
    let path = root.join("store");
    let store = Store::open(&path).unwrap();
    for n in 0..count {
        store.put(format!("k{n:05}").as_bytes(), b"base").unwrap();
    }
    let digest = store.checkpoint_to(root.join("initial")).unwrap();
    drop(store);
    let checkpoint = CheckpointStore::open(&path, root.join("initial"), &digest).unwrap();
    checkpoint.rollover_managed(root.join("managed")).unwrap();
    std::fs::canonicalize(path).unwrap()
}

fn runs_on_disk(path: &Path) -> Vec<PathBuf> {
    let mut runs: Vec<_> = std::fs::read_dir(path)
        .unwrap()
        .filter_map(|entry| {
            let path = entry.unwrap().path();
            path.extension()
                .is_some_and(|e| e == "emda-run")
                .then_some(path)
        })
        .collect();
    runs.sort();
    runs
}

fn reference(path: &str, parent: u64, boundary: u64, entries: u64, bytes: u64) -> DeltaRef {
    DeltaRef {
        path: PathBuf::from(path),
        digest: [0; 32],
        parent,
        boundary,
        entries,
        file_bytes: bytes,
    }
}

#[test]
fn chain_admission_is_checked_from_the_manifest_before_any_run_is_read() {
    let limits = DeltaLimits::new(16_384, 4 * 1024 * 1024);
    let ok = DeltaChain {
        log_id: [1; 16],
        runs: vec![
            reference("/missing/a", 100, 200, 16_384, 1_000),
            reference("/missing/b", 200, 300, 10, 1_000),
        ],
    };
    // The files do not exist: admission does not open them.
    admit_chain(&ok, 100, limits).unwrap();
    // Above the overlay bound a run is admitted under the large-run bounds.
    let large = DeltaChain {
        runs: vec![reference("/missing/a", 100, 200, 16_385, 1_000)],
        ..ok.clone()
    };
    admit_chain(&large, 100, limits).unwrap();
    let too_big = DeltaChain {
        runs: vec![reference(
            "/missing/a",
            100,
            200,
            1,
            limits.max_file_bytes + 1,
        )],
        ..ok.clone()
    };
    assert!(admit_chain(&too_big, 100, limits).is_err());
    let runs = (0..=MAX_PROTOTYPE_RUNS as u64)
        .map(|i| reference("/missing/x", 100 + i, 101 + i, 1, 100))
        .collect();
    assert!(admit_chain(&DeltaChain { runs, ..ok.clone() }, 100, limits).is_err());
    // The first run must continue from the verified base boundary.
    assert_eq!(
        admit_chain(&ok, 99, limits).unwrap_err().kind(),
        io::ErrorKind::InvalidData
    );
}

#[test]
fn a_consistent_forged_run_is_refused_by_the_replay_check() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 50);
    {
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        store.put(b"k00001", b"new").unwrap();
        store.put(b"z-added", b"value").unwrap();
        store.publish_delta().unwrap();
    }
    let selected = selection::load_with_deltas(&path).unwrap().unwrap();
    let chain = selected.deltas.clone().unwrap();
    let original = &chain.runs[0];
    let run = BlockRun::open(
        &original.path,
        written(original),
        DeltaLimits::new(16_384, 4 << 20).open_limits(original.entries),
    )
    .unwrap();
    // Turn a real write into a tombstone, with every digest consistent.
    let entries: Vec<RunEntry> = run
        .stream()
        .map(|entry| {
            entry.map(|(key, location)| {
                let location = if &key[..] == b"z-added" {
                    None
                } else {
                    location
                };
                (key, location)
            })
        })
        .collect::<io::Result<_>>()
        .unwrap();
    let forged = path.join("forged.emda-run");
    let made =
        delta_blocks::write_new(&forged, run.header, 1 << 20, entries.into_iter().map(Ok)).unwrap();
    let runs = vec![DeltaRef {
        path: forged,
        digest: made.digest,
        file_bytes: made.file_bytes,
        entries: made.entries,
        ..original.clone()
    }];
    let next = selected
        .with_deltas(Some(DeltaChain { runs, ..chain }))
        .unwrap();
    selection::publish(&path, &next, || Ok(()), |_| Ok(())).unwrap();
    let error = CheckpointStore::open_managed_with_deltas(&path)
        .err()
        .unwrap();
    assert!(
        error.to_string().contains("replay of its log range"),
        "{error}"
    );
}

/// Error injection (not a process kill): a failure just before the manifest
/// rename fences the handle and keeps the staged file; the old manifest stays.
type Inject = fn() -> io::Result<()>;
type InjectSync = fn(&Path) -> io::Result<()>;

fn hooks(before: Inject, sync: InjectSync, cleanup: Inject) -> Hooks<Inject, InjectSync, Inject> {
    Hooks {
        before_manifest: before,
        sync_manifest: sync,
        before_cleanup: cleanup,
    }
}

fn ok() -> io::Result<()> {
    Ok(())
}

fn fail() -> io::Result<()> {
    Err(io::Error::other("injected"))
}

fn sync_ok(path: &Path) -> io::Result<()> {
    selection::sync_ancestors(path)
}

fn sync_fail(_: &Path) -> io::Result<()> {
    Err(io::Error::other("injected directory sync failure"))
}

/// Error injection (not a process kill). Before the replacement starts the
/// failure is certain: the staged run is removed, the handle stays healthy
/// and a retry publishes. After the rename, a failed directory sync is
/// uncertain: the handle is fenced and every file is kept.
#[test]
fn publication_failures_are_classified_by_phase() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 50);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    store.put(b"k00002", b"changed").unwrap();
    {
        let mut state = store.write().unwrap();
        let error = store
            .fence_uncertain(&mut state, |store, state| {
                store.publish_delta_inner(state, None, hooks(fail, sync_ok, ok), |_| {})
            })
            .unwrap_err();
        assert_ne!(error.kind(), io::ErrorKind::Other, "{error}");
        assert!(!state.failed);
    }
    assert!(
        runs_on_disk(&path).is_empty(),
        "the certain failure removed its run"
    );
    assert_eq!(store.get(b"k00002").unwrap().unwrap(), b"changed");
    assert_cached_prefix(&store);
    {
        let mut state = store.write().unwrap();
        let error = store
            .fence_uncertain(&mut state, |store, state| {
                store.publish_delta_inner(state, None, hooks(ok, sync_fail, ok), |_| {})
            })
            .unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::Other);
        assert!(state.failed);
    }
    assert_eq!(runs_on_disk(&path).len(), 1, "the uncertain run is kept");
    assert!(store.get(b"k00002").is_err(), "the handle is fenced");
    drop(store);
    // The rename happened, so the reopened store selects the run.
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(reopened.delta_runs().unwrap(), 1);
    assert_eq!(reopened.get(b"k00002").unwrap().unwrap(), b"changed");
}

#[test]
fn merging_runs_keeps_reads_and_reopen_exact_and_removes_unheld_files() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    write_keys(&store, "a", 0..1_000);
    store.publish_delta().unwrap();
    // Rewrites, deletes of keys from the first run, and new keys.
    write_keys(&store, "a", 0..300);
    for n in 300..400 {
        store.delete(format!("a{n:06}").as_bytes()).unwrap();
    }
    store.delete(b"k00003").unwrap();
    store.publish_delta().unwrap();
    write_keys(&store, "b", 0..500);
    store.publish_delta().unwrap();
    let before: Vec<_> = store.scan(None, None, 1024).unwrap();
    let old = runs_on_disk(&path);
    assert_eq!(old.len(), 3);
    store.merge_deltas().unwrap();
    assert_eq!(store.delta_runs().unwrap(), 1);
    assert_eq!(store.scan(None, None, 1024).unwrap(), before);
    assert!(store.get(b"a000350").unwrap().is_none());
    assert!(store.get(b"k00003").unwrap().is_none());
    let now = runs_on_disk(&path);
    assert_eq!(now.len(), 1, "unheld inputs are removed after the manifest");
    assert!(old.iter().all(|file| !now.contains(file)));
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(reopened.delta_runs().unwrap(), 1);
    let mut after = None;
    let mut all = Vec::new();
    loop {
        let page = reopened.scan(after.as_deref(), None, 333).unwrap();
        if page.is_empty() {
            break;
        }
        after = Some(page.last().unwrap().0.clone());
        all.extend(page);
    }
    assert_eq!(all.len(), 100 - 1 + 1_000 - 100 + 500);
    assert_eq!(
        &all[..before.len().min(all.len())],
        &before[..before.len().min(all.len())]
    );
}

#[test]
fn a_snapshot_keeps_merged_inputs_on_disk_and_readable() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    write_keys(&store, "a", 0..500);
    store.publish_delta().unwrap();
    write_keys(&store, "b", 0..500);
    store.publish_delta().unwrap();
    let snapshot = store.snapshot().unwrap();
    let old = runs_on_disk(&path);
    store.merge_deltas().unwrap();
    // The snapshot still holds both inputs, so neither is removed.
    let now = runs_on_disk(&path);
    assert!(old.iter().all(|file| now.contains(file)), "{old:?} {now:?}");
    assert_eq!(now.len(), 3);
    assert_eq!(snapshot.get(b"a000010").unwrap().unwrap(), b"a000010");
    assert_eq!(snapshot.get(b"b000010").unwrap().unwrap(), b"b000010");
    drop(snapshot);
    drop(store);
    // The manifest selects only the merged run; the leftovers are unreferenced.
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(reopened.delta_runs().unwrap(), 1);
    assert_eq!(reopened.get(b"b000499").unwrap().unwrap(), b"b000499");
}

/// Error injection: a merge failing before its manifest rename fences the
/// handle and keeps every file; the old chain reopens unchanged. A failure
/// after the durable manifest, before cleanup, keeps the inputs.
/// Error injection for merges: a certain failure before the rename keeps
/// the old chain and removes the staged output; an uncertain directory sync
/// fences and keeps every file; a cleanup failure after the durable
/// manifest keeps the inputs without fencing.
#[test]
fn injected_merge_failures_keep_old_runs() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    write_keys(&store, "a", 0..300);
    store.publish_delta().unwrap();
    write_keys(&store, "b", 0..300);
    store.publish_delta().unwrap();
    {
        let mut state = store.write().unwrap();
        let error = store
            .fence_uncertain(&mut state, |store, state| {
                store.merge_deltas_inner(state, hooks(fail, sync_ok, ok))
            })
            .unwrap_err();
        assert_ne!(error.kind(), io::ErrorKind::Other);
        assert!(!state.failed);
        assert_eq!(state.view.deltas.len(), 2);
    }
    assert_eq!(
        runs_on_disk(&path).len(),
        2,
        "the staged output was removed"
    );
    {
        let mut state = store.write().unwrap();
        let error = store
            .fence_uncertain(&mut state, |store, state| {
                store.merge_deltas_inner(state, hooks(ok, sync_fail, ok))
            })
            .unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::Other);
        assert!(state.failed);
    }
    assert_eq!(runs_on_disk(&path).len(), 3, "inputs and output kept");
    drop(store);
    {
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        assert_eq!(store.delta_runs().unwrap(), 1, "the rename happened");
        assert_eq!(store.get(b"a000001").unwrap().unwrap(), b"a000001");
        // Make two runs again and fail only the cleanup.
        write_keys(&store, "c", 0..300);
        store.publish_delta().unwrap();
        let mut state = store.write().unwrap();
        let error = store
            .fence_uncertain(&mut state, |store, state| {
                store.merge_deltas_inner(state, hooks(ok, sync_ok, fail))
            })
            .unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::InvalidData);
        assert!(!state.failed);
        assert_eq!(state.view.deltas.len(), 1);
    }
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(store.delta_runs().unwrap(), 1);
    assert_eq!(store.get(b"b000299").unwrap().unwrap(), b"b000299");
    assert_eq!(store.get(b"c000299").unwrap().unwrap(), b"c000299");
}

#[test]
fn a_merged_run_above_the_overlay_bound_reopens_through_spill_verification() {
    let root = tempfile::tempdir().unwrap();
    let (path, model) = large_merged(root.path());
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(reopened.delta_runs().unwrap(), 1);
    check_model(&reopened, &model);
    assert!(stages_left(&path).is_empty(), "{:?}", stages_left(&path));
}

fn verify_directly(store: &CheckpointStore, limits: LargeRunLimits) -> io::Result<()> {
    let state = store.read().unwrap();
    let run = Arc::clone(&state.view.deltas[0]);
    drop(state);
    let mut hasher = crate::checkpoint::hash_log_prefix(&store.log, run.header.parent)?;
    verify_large_run(&store.log, &run, &mut hasher, limits, &store.path)
}

#[test]
fn spill_verification_honors_each_budget_and_always_removes_its_scratch() {
    let root = tempfile::tempdir().unwrap();
    let (path, _) = large_merged(root.path());
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    // Small chunks force several spill files and merges; it still matches.
    let small = LargeRunLimits {
        chunk_keys: 1_000,
        fan_in: 2,
        ..LARGE_RUN_LIMITS
    };
    verify_directly(&store, small).unwrap();
    assert!(stages_left(&path).is_empty());
    // The range has a known number of operations; one fewer is refused.
    let operations = 10_000 + 10_000 + 250 + 50 + 1_100;
    verify_directly(
        &store,
        LargeRunLimits {
            max_replay_operations: operations,
            ..small
        },
    )
    .unwrap();
    for (name, limits) in [
        (
            "replay operations",
            LargeRunLimits {
                max_replay_operations: operations - 1,
                ..small
            },
        ),
        (
            "scratch bytes (ENOSPC-like refusal)",
            LargeRunLimits {
                max_scratch_bytes: 4096,
                ..small
            },
        ),
        (
            "scratch read bytes",
            LargeRunLimits {
                max_scratch_read_bytes: 4096,
                ..small
            },
        ),
    ] {
        assert!(verify_directly(&store, limits).is_err(), "{name}");
        assert!(
            stages_left(&path).is_empty(),
            "{name}: {:?}",
            stages_left(&path)
        );
    }
}

#[test]
fn admission_refuses_a_run_one_over_the_large_bound_before_reading_it() {
    let limits = DeltaLimits::new(16_384, 4 * 1024 * 1024);
    let chain = |entries, bytes| DeltaChain {
        log_id: [1; 16],
        runs: vec![reference("/missing/a", 100, 200, entries, bytes)],
    };
    admit_chain(&chain(LARGE_RUN_LIMITS.max_entries, 1_000), 100, limits).unwrap();
    admit_chain(&chain(20_000, LARGE_RUN_LIMITS.max_file_bytes), 100, limits).unwrap();
    // An overlay-sized run keeps the overlay-sized file bound.
    assert!(admit_chain(&chain(1_000, limits.max_file_bytes + 1), 100, limits).is_err());
    for (entries, bytes) in [
        (LARGE_RUN_LIMITS.max_entries + 1, 1_000),
        (20_000, LARGE_RUN_LIMITS.max_file_bytes + 1),
    ] {
        assert_eq!(
            admit_chain(&chain(entries, bytes), 100, limits)
                .unwrap_err()
                .kind(),
            io::ErrorKind::InvalidInput
        );
    }
}

#[test]
fn a_late_damaged_log_record_in_a_large_run_fails_the_open_and_cleans_scratch() {
    let root = tempfile::tempdir().unwrap();
    let (path, _) = large_merged(root.path());
    let (parent, boundary) = {
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        let run = Arc::clone(&store.read().unwrap().view.deltas[0]);
        (run.header.parent, run.header.boundary)
    };
    // Damage a byte near the end of the run's range.
    let log = path.join("records.log");
    let mut bytes = std::fs::read(&log).unwrap();
    let at = (boundary - (boundary - parent) / 50) as usize;
    bytes[at] ^= 0x01;
    std::fs::write(&log, &bytes).unwrap();
    let error = CheckpointStore::open_managed_with_deltas(&path)
        .err()
        .unwrap();
    assert_eq!(error.kind(), io::ErrorKind::InvalidData, "{error}");
    assert!(stages_left(&path).is_empty(), "{:?}", stages_left(&path));
}

#[test]
fn a_damaged_run_block_fails_reads_and_scans_without_falling_back() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    // Shadow every base key so a fallback would be visible.
    for n in 0..100 {
        store.put(format!("k{n:05}").as_bytes(), b"delta").unwrap();
    }
    store.publish_delta().unwrap();
    let run = runs_on_disk(&path).pop().unwrap();
    let mut bytes = std::fs::read(&run).unwrap();
    bytes[delta_blocks::HEADER_BYTES + 3] ^= 1;
    std::fs::write(&run, &bytes).unwrap();
    let error = store.get(b"k00000").unwrap_err();
    assert_eq!(error.kind(), io::ErrorKind::InvalidData);
    assert!(store.scan(None, None, 10).is_err());
    assert!(store.get_many(&[&b"k00000"[..]]).is_err());
    let snapshot = store.snapshot().unwrap();
    assert!(snapshot.get(b"k00000").is_err());
}

#[test]
fn orphan_cleanup_spares_selected_held_and_foreign_entries_and_repeats() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    {
        // An interrupted publication leaves an unselected run behind; model
        // it with a copy of a real run under another valid name.
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        write_keys(&store, "a", 0..300);
        store.publish_delta().unwrap();
        let published = runs_on_disk(&path).pop().unwrap();
        std::fs::copy(
            &published,
            path.join("delta-00000000000000000002-dead.emda-run"),
        )
        .unwrap();
    }
    let leftover = vec![path.join("delta-00000000000000000002-dead.emda-run")];
    // Entries that look like runs but are not this store's names or files.
    std::fs::write(path.join("delta-notours.emda-run"), b"x").unwrap();
    std::os::unix::fs::symlink(
        &leftover[0],
        path.join("delta-00000000000000000001-abc.emda-run"),
    )
    .unwrap();
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    write_keys(&store, "b", 0..300);
    store.publish_delta().unwrap();
    write_keys(&store, "c", 0..300);
    store.publish_delta().unwrap();
    let selected: Vec<_> = runs_on_disk(&path)
        .into_iter()
        .filter(|run| !leftover.contains(run) && run.file_name().unwrap().len() > 30)
        .filter(|run| std::fs::symlink_metadata(run).unwrap().is_file())
        .collect();
    assert_eq!(selected.len(), 3);
    // A snapshot keeps both selected runs alive across a merge.
    let snapshot = store.snapshot().unwrap();
    store.merge_deltas().unwrap();
    let listed = store.delta_orphans().unwrap();
    assert_eq!(
        listed.runs, leftover,
        "held inputs and the merged run are kept"
    );
    assert_eq!(listed.skipped.len(), 2, "{listed:?}");
    // Dry run removed nothing.
    assert!(leftover[0].exists());
    drop(snapshot);
    let listed = store.delta_orphans().unwrap();
    let mut expected = leftover.clone();
    expected.extend(selected.iter().cloned());
    expected.sort();
    assert_eq!(listed.runs, expected);
    let removed = store.cleanup_delta_orphans().unwrap();
    assert_eq!(removed.runs, expected);
    assert!(expected.iter().all(|run| !run.exists()));
    assert!(path.join("delta-notours.emda-run").exists());
    assert!(
        std::fs::symlink_metadata(path.join("delta-00000000000000000001-abc.emda-run")).is_ok()
    );
    // Idempotent.
    let again = store.cleanup_delta_orphans().unwrap();
    assert!(again.runs.is_empty() && again.stages.is_empty());
    assert_eq!(store.get(b"c000299").unwrap().unwrap(), b"c000299");
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(reopened.get(b"a000001").unwrap().unwrap(), b"a000001");
}

#[test]
fn orphan_cleanup_refuses_when_the_manifest_changed_on_disk() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    write_keys(&store, "a", 0..100);
    store.publish_delta().unwrap();
    // Replace the manifest behind the handle's back with its base-only form.
    let selected = selection::load_with_deltas(&path).unwrap().unwrap();
    let base_only = selected.with_deltas(None).unwrap();
    selection::publish(&path, &base_only, || Ok(()), |_| Ok(())).unwrap();
    let runs = runs_on_disk(&path);
    assert!(store.cleanup_delta_orphans().is_err());
    assert_eq!(runs_on_disk(&path), runs, "nothing removed");
}

fn write_keys(store: &CheckpointStore, prefix: &str, range: std::ops::Range<u32>) {
    for start in range.clone().step_by(200) {
        let keys: Vec<_> = (start..(start + 200).min(range.end))
            .map(|n| format!("{prefix}{n:06}").into_bytes())
            .collect();
        let ops: Vec<_> = keys
            .iter()
            .map(|key| BatchOperation::Put { key, value: key })
            .collect();
        store.write_batch(&ops).unwrap();
    }
}

fn stages_left(path: &Path) -> Vec<String> {
    std::fs::read_dir(path)
        .unwrap()
        .map(|entry| entry.unwrap().file_name().to_string_lossy().into_owned())
        .filter(|name| name.starts_with(".emda-stage"))
        .collect()
}

/// A store with a merged run above the overlay bound: 20,000 new keys, hot
/// rewrites, and deletes of base keys and of keys from earlier runs, so the
/// merged run holds canonical tombstones the base alone would not explain.
fn large_merged(root: &Path) -> (PathBuf, std::collections::BTreeMap<Vec<u8>, Vec<u8>>) {
    let path = managed(root, 200);
    let mut model = std::collections::BTreeMap::new();
    for n in 0..200 {
        model.insert(format!("k{n:05}").into_bytes(), b"base".to_vec());
    }
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    write_keys(&store, "a", 0..10_000);
    store.publish_delta().unwrap();
    write_keys(&store, "b", 0..10_000);
    store.publish_delta().unwrap();
    for n in 0..10_000 {
        model.insert(
            format!("a{n:06}").into_bytes(),
            format!("a{n:06}").into_bytes(),
        );
        model.insert(
            format!("b{n:06}").into_bytes(),
            format!("b{n:06}").into_bytes(),
        );
    }
    for round in 0..5 {
        for n in 0..50 {
            let key = format!("a{n:06}").into_bytes();
            let value = format!("hot{round}").into_bytes();
            store.put(&key, &value).unwrap();
            model.insert(key, value);
        }
    }
    for n in (0..200).step_by(4) {
        let key = format!("k{n:05}").into_bytes();
        store.delete(&key).unwrap();
        model.remove(&key);
    }
    for n in (100..10_000).step_by(9) {
        let key = format!("b{n:06}").into_bytes();
        store.delete(&key).unwrap();
        model.remove(&key);
    }
    store.publish_delta().unwrap();
    store.merge_deltas().unwrap();
    assert_eq!(store.delta_runs().unwrap(), 1);
    let entries = store.read().unwrap().view.deltas[0].entries;
    assert!(entries > 16_384, "{entries}");
    (path, model)
}

fn check_model(store: &CheckpointStore, model: &std::collections::BTreeMap<Vec<u8>, Vec<u8>>) {
    for (key, value) in model {
        assert_eq!(store.get(key).unwrap().as_ref(), Some(value));
    }
    for n in (0..200).step_by(4) {
        assert!(store.get(format!("k{n:05}").as_bytes()).unwrap().is_none());
    }
    let mut after = None;
    let mut count = 0;
    loop {
        let page = store.scan(after.as_deref(), None, 1024).unwrap();
        if page.is_empty() {
            break;
        }
        for (key, value) in &page {
            assert_eq!(model.get(key), Some(value));
        }
        count += page.len();
        after = Some(page.last().unwrap().0.clone());
    }
    assert_eq!(count, model.len());
}

#[test]
fn selection_never_mixes_levels_never_skips_and_bounds_the_chain() {
    assert_eq!(select_merge(&[0, 0]), None);
    assert_eq!(select_merge(&[0, 0, 0]), Some(0..3));
    assert_eq!(select_merge(&[1, 0, 0, 0]), Some(1..4));
    assert_eq!(
        select_merge(&[1, 1, 0, 1]),
        None,
        "a level-0 run splits the level-1 group"
    );
    assert_eq!(select_merge(&[2, 2, 2]), None, "no level above MAX_LEVEL");
    assert_eq!(
        select_merge(&[2, 1, 1, 0, 0, 2, 2, 2]),
        Some(1..3),
        "fallback pair"
    );
    assert_eq!(
        select_merge(&[2, 1, 0, 2, 1, 0, 2, 1]),
        None,
        "no same-level neighbours"
    );
    // Exhaustive growth: publish a level-0 run, then merge until idle.
    let mut chain: Vec<u32> = Vec::new();
    let mut publishes = 0;
    loop {
        if chain.len() >= MAX_CHAIN_RUNS {
            break;
        }
        chain.push(0);
        publishes += 1;
        while let Some(range) = select_merge(&chain) {
            let levels = &chain[range.clone()];
            assert!(levels.iter().all(|&l| l == levels[0]), "{chain:?}");
            let level = levels[0] + 1;
            assert!(level <= MAX_LEVEL);
            chain.splice(range, [level]);
        }
        assert!(chain.len() <= MAX_CHAIN_RUNS, "{chain:?}");
    }
    // With levels 0..=2 the chain holds about 3 * 3 * (MAX_CHAIN_RUNS - 4)
    // overlay-sized runs before it is full.
    assert!(publishes >= 40, "{publishes}");
    // Random maintenance schedules: merges are optional at every step.
    let mut seed = 0x51ed_u64;
    for _ in 0..2_000 {
        let mut chain: Vec<u32> = Vec::new();
        for _ in 0..60 {
            if chain.len() >= MAX_CHAIN_RUNS {
                break;
            }
            chain.push(0);
            seed ^= seed << 13;
            seed ^= seed >> 7;
            seed ^= seed << 17;
            let merges = seed % 3;
            for _ in 0..merges {
                let Some(range) = select_merge(&chain) else {
                    break;
                };
                let level = chain[range.start];
                assert!(chain[range.clone()].iter().all(|&l| l == level));
                chain.splice(range, [level + 1]);
                assert!(chain.iter().all(|&l| l <= MAX_LEVEL));
            }
        }
    }
}

fn model_of(store: &CheckpointStore) -> Vec<(Vec<u8>, Vec<u8>)> {
    let mut after: Option<Vec<u8>> = None;
    let mut all = Vec::new();
    loop {
        let page = store.scan(after.as_deref(), None, 1024).unwrap();
        if page.is_empty() {
            return all;
        }
        after = Some(page.last().unwrap().0.clone());
        all.extend(page);
    }
}

fn three_runs(store: &CheckpointStore) {
    for prefix in ["a", "b", "c"] {
        write_keys(store, prefix, 0..400);
        store.publish_delta().unwrap();
    }
}

fn no_barrier() -> io::Result<()> {
    Ok(())
}

#[test]
fn maintenance_merges_while_writes_and_new_runs_continue() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    three_runs(&store);
    assert_eq!(
        store
            .run_delta_maintenance_with(
                MaintenanceBarriers {
                    after_capture: &mut || {
                        // Between capture and publication: rewrites and deletes of
                        // captured keys, new keys, and a new published run.
                        write_keys(&store, "a", 0..50);
                        store.delete(b"b000007").unwrap();
                        write_keys(&store, "d", 0..200);
                        store.publish_delta().unwrap();
                        write_keys(&store, "e", 0..10);
                        Ok(())
                    },
                    before_publish: &mut no_barrier,
                },
                no_hooks(),
            )
            .unwrap(),
        MaintenanceOutcome::Merged {
            inputs: 3,
            entries: 1_200
        }
    );
    // The merged run replaced the three oldest; the newer run and the
    // overlay are kept.
    {
        let state = store.read().unwrap();
        let levels: Vec<u32> = state
            .view
            .deltas
            .iter()
            .map(|run| run.header.level)
            .collect();
        assert_eq!(levels, vec![1, 0]);
        assert!(!state.view.overlay.is_empty());
    }
    assert!(store.get(b"b000007").unwrap().is_none());
    assert_eq!(store.get(b"e000009").unwrap().unwrap(), b"e000009");
    let before = model_of(&store);
    assert_eq!(before.len(), 100 + 400 * 3 - 1 + 200 + 10);
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(model_of(&reopened), before);
}

#[test]
fn maintenance_with_changed_inputs_or_manifest_is_stale_and_cleans_up() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    three_runs(&store);
    // Another merge replaces the captured runs first.
    let outcome = store
        .run_delta_maintenance_with(
            MaintenanceBarriers {
                after_capture: &mut || store.merge_deltas(),
                before_publish: &mut no_barrier,
            },
            no_hooks(),
        )
        .unwrap();
    assert_eq!(outcome, MaintenanceOutcome::Stale);
    // The stale output is removed. The captured inputs were held by the
    // in-flight step during the other merge, so they wait for cleanup.
    assert_eq!(runs_on_disk(&path).len(), 4);
    assert_eq!(store.cleanup_delta_orphans().unwrap().runs.len(), 3);
    assert_eq!(runs_on_disk(&path).len(), 1);
    assert!(!store.read().unwrap().failed);
    let before = model_of(&store);
    // The manifest on disk changes behind the handle.
    write_keys(&store, "x", 0..10);
    store.publish_delta().unwrap();
    three_runs(&store);
    let runs = runs_on_disk(&path);
    let outcome = store
        .run_delta_maintenance_with(
            MaintenanceBarriers {
                after_capture: &mut no_barrier,
                before_publish: &mut || {
                    let selected = selection::load_with_deltas(&path)?.unwrap();
                    let changed = selected.with_deltas(None)?;
                    selection::publish(&path, &changed, || Ok(()), |_| Ok(()))
                },
            },
            no_hooks(),
        )
        .unwrap();
    assert_eq!(outcome, MaintenanceOutcome::Stale);
    assert_eq!(runs_on_disk(&path), runs, "nothing published or removed");
    assert!(before.len() < model_of(&store).len());
}

#[test]
fn a_long_snapshot_keeps_maintenance_inputs_until_released() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    three_runs(&store);
    let snapshot = store.snapshot().unwrap();
    let inputs = runs_on_disk(&path);
    write_keys(&store, "a", 0..10);
    assert!(matches!(
        store.run_delta_maintenance().unwrap(),
        MaintenanceOutcome::Merged { inputs: 3, .. }
    ));
    assert!(inputs.iter().all(|run| run.exists()));
    assert!(store.delta_orphans().unwrap().runs.is_empty());
    assert_eq!(snapshot.get(b"c000399").unwrap().unwrap(), b"c000399");
    drop(snapshot);
    assert_eq!(store.cleanup_delta_orphans().unwrap().runs, inputs);
    assert_eq!(store.get(b"c000399").unwrap().unwrap(), b"c000399");
}

#[test]
fn cleanup_spares_a_run_staged_by_in_flight_maintenance() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    three_runs(&store);
    let mut seen = DeltaOrphans::default();
    let outcome = store
        .run_delta_maintenance_with(
            MaintenanceBarriers {
                after_capture: &mut no_barrier,
                before_publish: &mut || {
                    seen = store.cleanup_delta_orphans()?;
                    Ok(())
                },
            },
            no_hooks(),
        )
        .unwrap();
    assert!(seen.runs.is_empty(), "{seen:?}");
    assert!(matches!(outcome, MaintenanceOutcome::Merged { .. }));
    drop(store);
    CheckpointStore::open_managed_with_deltas(&path).unwrap();
}

#[test]
fn maintenance_publication_failures_are_classified_by_phase() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    three_runs(&store);
    let barriers = || MaintenanceBarriers {
        after_capture: Box::leak(Box::new(no_barrier)),
        before_publish: Box::leak(Box::new(no_barrier)),
    };
    let error = store
        .run_delta_maintenance_with(barriers(), hooks(fail, sync_ok, ok))
        .unwrap_err();
    assert_ne!(error.kind(), io::ErrorKind::Other);
    assert!(!store.read().unwrap().failed);
    assert_eq!(
        runs_on_disk(&path).len(),
        3,
        "certain failure: output removed"
    );
    let error = store
        .run_delta_maintenance_with(barriers(), hooks(ok, sync_fail, ok))
        .unwrap_err();
    assert_eq!(error.kind(), io::ErrorKind::Other);
    assert!(store.get(b"a000001").is_err(), "uncertain: fenced");
    assert_eq!(runs_on_disk(&path).len(), 4, "uncertain: every file kept");
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(reopened.delta_runs().unwrap(), 1);
    assert_eq!(reopened.get(b"c000001").unwrap().unwrap(), b"c000001");
}

fn base_files(path: &Path) -> Vec<PathBuf> {
    let mut files: Vec<_> = std::fs::read_dir(path)
        .unwrap()
        .map(|entry| entry.unwrap().path())
        .filter(|path| path.extension().is_some_and(|e| e == "emda-base"))
        .collect();
    files.sort();
    files
}

#[test]
fn folding_applies_runs_to_the_base_and_keeps_the_overlay() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    three_runs(&store);
    for n in (0..100).step_by(5) {
        store.delete(format!("k{n:05}").as_bytes()).unwrap();
    }
    store.publish_delta().unwrap();
    write_keys(&store, "z", 0..20);
    let before = model_of(&store);
    let outcome = store.fold_deltas_into_base().unwrap();
    assert_eq!(
        outcome,
        MaintenanceOutcome::Folded {
            runs: 4,
            keys: (100 - 20 + 1_200) as u64
        }
    );
    assert_eq!(store.delta_runs().unwrap(), 0);
    assert_eq!(model_of(&store), before);
    assert!(store.get(b"k00005").unwrap().is_none());
    assert!(runs_on_disk(&path).is_empty(), "unheld folded runs removed");
    assert_cached_prefix(&store);
    assert_eq!(base_files(&path).len(), 1);
    drop(store);
    // Without runs the manifest is V1 again, so both opens work.
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_cached_prefix(&reopened);
    assert_eq!(model_of(&reopened), before);
    drop(reopened);
    let plain = CheckpointStore::open_managed(&path).unwrap();
    assert_eq!(model_of(&plain), before);
}

#[test]
fn writes_and_runs_during_a_fold_survive_and_later_tombstones_still_hide_base_keys() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    three_runs(&store);
    let snapshot = store.snapshot().unwrap();
    let outcome = store
        .fold_into_base_with(
            MaintenanceBarriers {
                after_capture: &mut || {
                    // A newer run deletes a key the folded base will hold,
                    // and an overlay write deletes another.
                    store.delete(b"k00010")?;
                    store.delete(b"a000010")?;
                    write_keys(&store, "n", 0..50);
                    store.publish_delta()?;
                    store.delete(b"k00011")?;
                    store.put(b"a000020", b"late")?;
                    Ok(())
                },
                before_publish: &mut no_barrier,
            },
            no_hooks(),
        )
        .unwrap();
    assert!(matches!(
        outcome,
        MaintenanceOutcome::Folded { runs: 3, .. }
    ));
    assert_cached_prefix(&store);
    assert_eq!(store.delta_runs().unwrap(), 1, "the newer run is kept");
    for key in [&b"k00010"[..], b"a000010", b"k00011"] {
        assert!(store.get(key).unwrap().is_none(), "{key:?} came back");
    }
    assert_eq!(store.get(b"a000020").unwrap().unwrap(), b"late");
    assert_eq!(store.get(b"n000049").unwrap().unwrap(), b"n000049");
    // The snapshot still reads the old base and runs.
    assert_eq!(snapshot.get(b"k00010").unwrap().unwrap(), b"base");
    assert_eq!(snapshot.get(b"a000020").unwrap().unwrap(), b"a000020");
    assert!(snapshot.get(b"n000001").unwrap().is_none());
    let before = model_of(&store);
    drop(snapshot);
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(model_of(&reopened), before);
}

#[test]
fn concurrent_folds_publish_once_and_the_other_is_stale() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    three_runs(&store);
    let mut inner = None;
    let outcome = store
        .fold_into_base_with(
            MaintenanceBarriers {
                after_capture: &mut || {
                    inner = Some(store.fold_deltas_into_base()?);
                    Ok(())
                },
                before_publish: &mut no_barrier,
            },
            no_hooks(),
        )
        .unwrap();
    assert!(matches!(inner, Some(MaintenanceOutcome::Folded { .. })));
    assert_eq!(outcome, MaintenanceOutcome::Stale);
    assert_eq!(base_files(&path).len(), 1, "the stale base was removed");
    assert!(!store.read().unwrap().failed);
    let before = model_of(&store);
    drop(store);
    assert_eq!(
        model_of(&CheckpointStore::open_managed_with_deltas(&path).unwrap()),
        before
    );
}

#[test]
fn fold_publication_failures_are_classified_by_phase() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    three_runs(&store);
    let barriers = || MaintenanceBarriers {
        after_capture: Box::leak(Box::new(no_barrier)),
        before_publish: Box::leak(Box::new(no_barrier)),
    };
    let error = store
        .fold_into_base_with(barriers(), hooks(fail, sync_ok, ok))
        .unwrap_err();
    assert_ne!(error.kind(), io::ErrorKind::Other);
    assert!(
        base_files(&path).is_empty(),
        "certain failure: base removed"
    );
    assert_eq!(store.delta_runs().unwrap(), 3);
    let error = store
        .fold_into_base_with(barriers(), hooks(ok, sync_fail, ok))
        .unwrap_err();
    assert_eq!(error.kind(), io::ErrorKind::Other);
    assert!(store.get(b"a000001").is_err(), "uncertain: fenced");
    assert_eq!(base_files(&path).len(), 1);
    assert_eq!(runs_on_disk(&path).len(), 3, "every file kept");
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(reopened.delta_runs().unwrap(), 0, "the rename happened");
    assert_eq!(reopened.get(b"c000399").unwrap().unwrap(), b"c000399");
}

#[test]
fn repeated_folds_let_a_chain_that_used_to_fill_keep_growing() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let mut folds = 0;
    // Small runs: without folding the 10-run chain fills after about 40.
    for round in 0..120u32 {
        write_keys(&store, &format!("r{round:03}-"), 0..20);
        store
            .delete(format!("k{:05}", round % 100).as_bytes())
            .unwrap();
        store.publish_delta().unwrap();
        loop {
            match store.run_delta_maintenance().unwrap() {
                MaintenanceOutcome::Merged { .. } => {}
                MaintenanceOutcome::Folded { .. } => folds += 1,
                MaintenanceOutcome::Idle => break,
                MaintenanceOutcome::Stale => panic!("no concurrent change"),
            }
        }
        assert!(store.delta_runs().unwrap() < MAX_CHAIN_RUNS);
    }
    assert!(folds >= 2, "{folds}");
    let before = model_of(&store);
    assert_eq!(before.len(), 120 * 20);
    // Old bases this store created are removable once unselected.
    let removed = store.cleanup_delta_orphans().unwrap();
    assert_eq!(base_files(&path).len(), 1, "{removed:?}");
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(model_of(&reopened), before);
}

#[test]
fn cleanup_keeps_old_bases_while_a_snapshot_is_active() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    three_runs(&store);
    store.fold_deltas_into_base().unwrap();
    three_runs(&store);
    let snapshot = store.snapshot().unwrap();
    store.fold_deltas_into_base().unwrap();
    assert_eq!(base_files(&path).len(), 2);
    let listed = store.delta_orphans().unwrap();
    assert!(
        listed
            .runs
            .iter()
            .all(|p| p.extension().unwrap() != "emda-base")
    );
    assert_eq!(snapshot.get(b"c000001").unwrap().unwrap(), b"c000001");
    drop(snapshot);
    store.cleanup_delta_orphans().unwrap();
    assert_eq!(base_files(&path).len(), 1);
    assert_eq!(store.get(b"c000001").unwrap().unwrap(), b"c000001");
}

/// Appends continue while the new base is written and verified outside the
/// writer gate; the log and witness advance meanwhile, and the witness is
/// checked only when publishing under the gate.
#[test]
fn a_fold_tolerates_appends_while_it_builds_the_new_base() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    three_runs(&store);
    let stop = std::sync::atomic::AtomicBool::new(false);
    let (outcome, written) = std::thread::scope(|scope| {
        let mut writer = None;
        let outcome = store.fold_into_base_with(
            MaintenanceBarriers {
                after_capture: &mut || {
                    writer = Some(scope.spawn(|| {
                        let mut n = 0u32;
                        while !stop.load(std::sync::atomic::Ordering::Acquire) || n < 50 {
                            store.put(format!("w{n:06}").as_bytes(), b"v").unwrap();
                            n += 1;
                        }
                        n
                    }));
                    Ok(())
                },
                before_publish: &mut || {
                    stop.store(true, std::sync::atomic::Ordering::Release);
                    Ok(())
                },
            },
            no_hooks(),
        );
        (outcome, writer.unwrap().join().unwrap())
    });
    assert!(matches!(
        outcome.unwrap(),
        MaintenanceOutcome::Folded { runs: 3, .. }
    ));
    for n in 0..written {
        assert_eq!(
            store.get(format!("w{n:06}").as_bytes()).unwrap().unwrap(),
            b"v"
        );
    }
    let before = model_of(&store);
    drop(store);
    assert_eq!(
        model_of(&CheckpointStore::open_managed_with_deltas(&path).unwrap()),
        before
    );
}

#[test]
fn publication_checks_last_change_and_requires_every_key_in_both_directions() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 1);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let start = store.log.len().unwrap();
    store.put(b"a", b"same").unwrap();
    let stale = store.read().unwrap().view.overlay[b"a".as_slice()];
    store
        .write_batch(&[
            BatchOperation::Delete { key: b"a" },
            BatchOperation::Put {
                key: b"a",
                value: b"same",
            },
            BatchOperation::Put {
                key: b"a\0",
                value: b"",
            },
            BatchOperation::Delete { key: b"a\0" },
            BatchOperation::Delete { key: b"k00000" },
        ])
        .unwrap();
    let end = store.log.len().unwrap();
    let mut hash = Sha256::new();
    let correct = replay_changes(&store.log, start, end, &mut hash, 3).unwrap();
    assert_eq!(correct.len(), 3);
    assert_ne!(correct[b"a".as_slice()], stale);
    let check = |overlay: &Changes, limit| {
        let mut replay = Sha256::new();
        verify_overlay(&store.log, start, end, &mut replay, overlay, limit)?;
        assert_eq!(hash.clone().finalize(), replay.finalize());
        Ok::<_, io::Error>(())
    };
    check(&correct, 3).unwrap();
    assert_eq!(
        check(&correct, 2).unwrap_err().kind(),
        io::ErrorKind::InvalidData
    );
    let mut wrong = correct.clone();
    wrong.insert(Arc::from(b"a".as_slice()), stale);
    assert!(check(&wrong, 3).is_err());
    let mut wrong = correct.clone();
    wrong.remove(b"a\0".as_slice());
    assert!(check(&wrong, 3).is_err());
    let mut wrong = correct;
    wrong.insert(Arc::from(b"unseen".as_slice()), None);
    assert!(check(&wrong, 4).is_err());
    store.publish_delta().unwrap();
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(reopened.get(b"a").unwrap().unwrap(), b"same");
    assert_eq!(reopened.get(b"a\0").unwrap(), None);
    assert_eq!(reopened.get(b"k00000").unwrap(), None);
}

#[test]
fn publication_replays_shared_prefixes_and_checks_superseded_record_crc() {
    use std::os::unix::fs::FileExt;
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 0);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let mut keys = Vec::new();
    for i in 0..256u16 {
        let mut key = vec![0xff; 1022];
        key.extend_from_slice(&i.to_be_bytes());
        keys.push(key);
    }
    store.put(&keys[0], b"superseded").unwrap();
    let old_end = store.log.len().unwrap();
    for chunk in keys.rchunks(32) {
        let writes: Vec<_> = chunk
            .iter()
            .rev()
            .map(|key| BatchOperation::Put {
                key,
                value: b"final",
            })
            .collect();
        store.write_batch(&writes).unwrap();
    }
    let log = std::fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open(path.join("records.log"))
        .unwrap();
    let mut byte = [0];
    log.read_exact_at(&mut byte, old_end - 1).unwrap();
    log.write_all_at(&[byte[0] ^ 1], old_end - 1).unwrap();
    assert_eq!(
        store.publish_delta().unwrap_err().kind(),
        io::ErrorKind::InvalidData
    );
    assert!(runs_on_disk(&path).is_empty());
    log.write_all_at(&byte, old_end - 1).unwrap();
    drop(log);
    store.publish_delta().unwrap();
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    for key in keys {
        assert_eq!(reopened.get(&key).unwrap().unwrap(), b"final");
    }
}

#[test]
fn replay_allows_committed_reads_and_snapshot_but_excludes_writers() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 3);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    store.put(b"k00000", b"previous run").unwrap();
    store.publish_delta().unwrap();
    store.put(b"k00001", b"published").unwrap();
    store.delete(b"k00002").unwrap();
    let mut snapshot = None;
    let mut phases = Vec::new();
    {
        let mut state = store.write().unwrap();
        store
            .publish_delta_inner(&mut state, None, no_hooks(), |phase| {
                phases.push(phase);
                assert!(matches!(
                    store.writers.try_read(),
                    Err(std::sync::TryLockError::WouldBlock)
                ));
                assert!(store.state.try_read().is_ok());
                assert_eq!(store.delta_runs().unwrap(), 1);
                assert_eq!(store.get(b"k00000").unwrap().unwrap(), b"previous run");
                assert_eq!(store.get(b"k00001").unwrap().unwrap(), b"published");
                assert!(store.get(b"k00002").unwrap().is_none());
                snapshot = Some(store.snapshot().unwrap());
            })
            .unwrap();
        assert!(matches!(
            store.state.try_read(),
            Err(std::sync::TryLockError::WouldBlock)
        ));
    }
    assert_eq!(store.delta_runs().unwrap(), 2);
    store.put(b"k00001", b"later").unwrap();
    store.put(b"k00002", b"restored").unwrap();
    assert!(phases == [PublishPhase::Replay, PublishPhase::Readback]);
    let pinned = snapshot.unwrap();
    assert_eq!(pinned.get(b"k00001").unwrap().unwrap(), b"published");
    assert!(pinned.get(b"k00002").unwrap().is_none());
    assert_eq!(store.get(b"k00001").unwrap().unwrap(), b"later");
}

#[test]
fn intervening_state_poison_prevents_staging_or_publication() {
    for at in [PublishPhase::Replay, PublishPhase::Readback] {
        poison_publication(at);
    }
}

fn poison_publication(at: PublishPhase) {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 1);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    store.put(b"k00000", b"ack").unwrap();
    {
        let mut state = store.write().unwrap();
        let err = store
            .publish_delta_inner(&mut state, None, no_hooks(), |phase| {
                if phase != at {
                    return;
                }
                assert_eq!(
                    runs_on_disk(&path).len(),
                    usize::from(at == PublishPhase::Readback)
                );
                assert!(store.state.try_read().is_ok());
                let fault = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                    let _guard = store.state.write().unwrap();
                    panic!("intervening state writer panic");
                }));
                assert!(fault.is_err());
            })
            .unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::Other);
    }
    assert!(store.get(b"k00000").is_err());
    assert!(runs_on_disk(&path).is_empty());
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(path).unwrap();
    assert_eq!(reopened.delta_runs().unwrap(), 0);
    assert_eq!(reopened.get(b"k00000").unwrap().unwrap(), b"ack");
}

#[test]
fn overlap_rechecks_late_changes_selection_and_log_integrity() {
    use std::os::unix::fs::FileExt;
    for case in ["late", "none", "stale", "early_damage", "late_damage"] {
        let root = tempfile::tempdir().unwrap();
        let path = managed(root.path(), 1);
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        let value = vec![5; 8 << 20];
        for _ in 0..7 {
            store.put(b"k", &value).unwrap();
        }
        let result = store.overlap(
            || false,
            || {
                if case == "none" {
                    return;
                }
                if case == "stale" {
                    store.publish_delta().unwrap();
                }
                store.put(b"k", b"replacement").unwrap();
                store.delete(b"k00000").unwrap();
                store.put(b"new", b"late bytes").unwrap();
                if case.ends_with("damage") {
                    let f = std::fs::OpenOptions::new()
                        .write(true)
                        .open(path.join("records.log"))
                        .unwrap();
                    let pos = if case == "early_damage" {
                        1234
                    } else {
                        f.metadata().unwrap().len() - 6
                    };
                    f.write_all_at(&[0xfa], pos).unwrap();
                }
            },
        );
        if case.ends_with("damage") {
            assert_eq!(result.unwrap_err().kind(), io::ErrorKind::InvalidData);
            assert!(runs_on_disk(&path).is_empty());
            continue;
        }
        assert_eq!(result.unwrap(), case != "stale");
        assert_eq!(runs_on_disk(&path).len(), 1);
        assert_eq!(store.read().unwrap().view.tail_bytes > 0, case == "stale");
        drop(store);
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        if case == "none" {
            assert_eq!(store.get(b"k").unwrap(), Some(value));
        } else {
            assert_eq!(store.get(b"k").unwrap().unwrap(), b"replacement");
            assert_eq!(store.get(b"new").unwrap().unwrap(), b"late bytes");
            assert_eq!(store.get(b"k00000").unwrap(), None);
        }
    }
}

#[test]
fn overlap_worker_requires_opt_in_and_clears_pending_work_on_stop() {
    use std::time::{Duration, Instant};
    for mode in ["default", "paused_stop", "batch", "group"] {
        let root = tempfile::tempdir().unwrap();
        let path = managed(root.path(), 1);
        let store = Arc::new(CheckpointStore::open_managed_with_deltas(&path).unwrap());
        store.set_delta_group_commit(mode == "group").unwrap();
        let worker = if mode == "default" {
            CheckpointStore::start_delta_maintenance_worker(&store)
        } else {
            CheckpointStore::start_delta_maintenance_worker_with_replay(&store)
        }
        .unwrap();
        worker.pause();
        let value = vec![7; 8 << 20];
        for _ in 0..7 {
            if mode == "group" {
                store.put(b"hot", &value).unwrap();
            } else {
                store
                    .write_batch(&[BatchOperation::Put {
                        key: b"hot",
                        value: &value,
                    }])
                    .unwrap();
            }
        }
        assert!(runs_on_disk(&path).is_empty());
        let wait = |ready: &dyn Fn() -> bool| {
            let deadline = Instant::now() + Duration::from_secs(30);
            while !ready() {
                assert!(Instant::now() < deadline, "{mode}");
                std::thread::sleep(Duration::from_millis(5));
            }
        };
        if mode == "paused_stop" {
            worker.stop();
            let next = CheckpointStore::start_delta_maintenance_worker_with_replay(&store).unwrap();
            wait(&|| next.status().steps > 0);
            assert_eq!(next.stop().errors, 0);
        } else {
            let steps = worker.status().steps;
            store.delta_capacity.request();
            worker.resume();
            wait(&|| {
                worker.status().steps > steps
                    && (mode == "default" || store.read().unwrap().view.tail_bytes == 0)
            });
            assert_eq!(worker.stop().errors, 0);
        }
        if matches!(mode, "default" | "paused_stop") {
            assert!(runs_on_disk(&path).is_empty());
            let cancelled = std::cell::Cell::new(false);
            assert!(
                !store
                    .overlap(|| cancelled.get(), || cancelled.set(true))
                    .unwrap()
            );
            assert!(cancelled.get());
            assert!(runs_on_disk(&path).is_empty());
            // Crossing the hard bound still publishes synchronously.
            store.put(b"hot", &value).unwrap();
        }
        assert_eq!(runs_on_disk(&path).len(), 1);
        drop(store);
        let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        assert_eq!(reopened.get(b"hot").unwrap(), Some(value));
    }
}

#[test]
fn fold_never_rebinds_a_damaged_base_after_first_publication() {
    use std::os::unix::fs::FileExt;
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let log = std::fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open(path.join("records.log"))
        .unwrap();
    let mut byte = [0];
    log.read_exact_at(&mut byte, 200).unwrap();
    log.write_all_at(&[byte[0] ^ 0xff], 200).unwrap();
    store.put(b"added", b"value").unwrap();
    store.publish_delta().unwrap();
    let selected = std::fs::read(path.join("checkpoint.selection")).unwrap();
    assert_eq!(
        store.fold_deltas_into_base().unwrap_err().kind(),
        io::ErrorKind::InvalidData
    );
    assert_eq!(
        std::fs::read(path.join("checkpoint.selection")).unwrap(),
        selected
    );
    drop(store);
    assert!(CheckpointStore::open_managed_with_deltas(&path).is_err());
    log.write_all_at(&byte, 200).unwrap();
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(reopened.get(b"added").unwrap().unwrap(), b"value");
}

fn assert_cached_prefix(store: &CheckpointStore) {
    let state = store.read().unwrap();
    let cached = state.prefix_hash.as_ref().unwrap();
    assert_eq!(cached.log_id, store.log.id());
    assert_eq!(cached.boundary, state.view.suffix_start());
    let actual = crate::checkpoint::hash_log_prefix(&store.log, cached.boundary).unwrap();
    assert_eq!(cached.hasher.clone().finalize(), actual.finalize());
}

#[test]
fn missing_hash_rechecks_the_selected_base_or_latest_run_before_publication() {
    use std::os::unix::fs::FileExt;
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let log = std::fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open(path.join("records.log"))
        .unwrap();
    for key in [b"first".as_slice(), b"second"] {
        store.put(key, b"present").unwrap();
        let selected = std::fs::read(path.join("checkpoint.selection")).unwrap();
        let at = store.read().unwrap().view.suffix_start() - 1;
        store.write().unwrap().prefix_hash = None;
        let mut byte = [0];
        log.read_exact_at(&mut byte, at).unwrap();
        log.write_all_at(&[byte[0] ^ 0xff], at).unwrap();
        assert_eq!(
            store.publish_delta().unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
        assert_eq!(
            std::fs::read(path.join("checkpoint.selection")).unwrap(),
            selected
        );
        log.write_all_at(&byte, at).unwrap();
        store.publish_delta().unwrap();
        assert_cached_prefix(&store);
    }
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_cached_prefix(&reopened);
    assert_eq!(reopened.get(b"second").unwrap().unwrap(), b"present");
}

#[test]
fn overlap_continues_after_fold_and_base_only_reopen() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 1);
    let mut store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let value = vec![0x42; 8 << 20];
    for round in 0..3 {
        assert_cached_prefix(&store);
        for _ in 0..7 {
            store.put(b"hot", &value).unwrap();
        }
        assert!(
            store
                .overlap(|| false, || store.put(b"hot", &[round]).unwrap())
                .unwrap()
        );
        assert_cached_prefix(&store);
        store.fold_deltas_into_base().unwrap();
        assert_cached_prefix(&store);
        if round != 0 {
            drop(store);
            store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        }
        assert_eq!(store.get(b"hot").unwrap(), Some(vec![round]));
    }
}

#[test]
fn cancelled_replay_discards_partial_digest_and_rechecks_unvisited_bytes() {
    use std::cell::Cell;
    use std::os::unix::fs::FileExt;

    for small in [false, true] {
        let root = tempfile::tempdir().unwrap();
        let path = managed(root.path(), 1);
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        if small {
            let keys: Vec<_> = (0..256).map(|n| format!("key{n}")).collect();
            let ops: Vec<_> = keys
                .iter()
                .map(|k| BatchOperation::Put {
                    key: k.as_bytes(),
                    value: b"x",
                })
                .collect();
            store.write_batch(&ops).unwrap();
        }
        let value = vec![42; 8 << 20];
        for _ in 0..7 {
            store.put(b"hot", &value).unwrap();
        }

        // Damage the first large record after the first polling point.
        // A cancelled scan must stop before it. A retry must detect it.
        let file = std::fs::OpenOptions::new()
            .read(true)
            .write(true)
            .open(path.join("records.log"))
            .unwrap();
        let offset = file.metadata().unwrap().len() - (if small { 51 } else { 43 } << 20);
        let mut original = [0];
        file.read_exact_at(&mut original, offset).unwrap();
        assert_eq!(original, [42]);
        file.write_all_at(&[0], offset).unwrap();
        let polls = Cell::new(0);
        let published = store
            .overlap(
                || {
                    polls.set(polls.get() + 1);
                    polls.get() == 3
                },
                || {},
            )
            .unwrap();
        assert!(!published);
        assert_eq!(polls.get(), 3);
        assert!(runs_on_disk(&path).is_empty());
        assert_eq!(
            store.overlap(|| false, || {}).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
        assert!(runs_on_disk(&path).is_empty());
        file.write_all_at(&original, offset).unwrap();
        file.sync_all().unwrap();
        drop(file);
        store.put(b"late", b"ack").unwrap();
        assert!(store.overlap(|| false, || {}).unwrap());
        drop(store);
        let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        assert_eq!(reopened.get(b"hot").unwrap(), Some(value));
        assert_eq!(reopened.get(b"late").unwrap().unwrap(), b"ack");
        if small {
            assert_eq!(reopened.get(b"key255").unwrap().unwrap(), b"x");
        }
    }
}
