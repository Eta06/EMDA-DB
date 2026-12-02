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
    // A run the reopen could not verify within its bound is refused.
    let too_many = DeltaChain {
        runs: vec![reference("/missing/a", 100, 200, 16_385, 1_000)],
        ..ok.clone()
    };
    assert_eq!(
        admit_chain(&too_many, 100, limits).unwrap_err().kind(),
        io::ErrorKind::InvalidInput
    );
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
        DeltaLimits::new(16_384, 4 << 20).open_limits(),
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
#[test]
fn injected_failure_before_the_manifest_rename_fences_and_keeps_files() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 50);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    store
        .write_batch(&[BatchOperation::Put {
            key: b"k00002",
            value: b"changed",
        }])
        .unwrap();
    let mut state = store.write().unwrap();
    let error = store
        .fence_uncertain(&mut state, |store, state| {
            store.publish_delta_inner(
                state,
                Hooks {
                    before_manifest: || Err(io::Error::other("injected before rename")),
                    before_cleanup: || Ok(()),
                },
            )
        })
        .unwrap_err();
    assert_eq!(error.kind(), io::ErrorKind::Other);
    assert!(state.failed);
    drop(state);
    assert_eq!(runs_on_disk(&path).len(), 1, "the staged run is kept");
    assert!(store.get(b"k00002").is_err(), "the handle is fenced");
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(reopened.delta_runs().unwrap(), 0);
    assert_eq!(reopened.get(b"k00002").unwrap().unwrap(), b"changed");
    reopened.publish_delta().unwrap();
    assert_eq!(runs_on_disk(&path).len(), 2, "a new file, the old one kept");
    drop(reopened);
    let again = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(again.get(b"k00002").unwrap().unwrap(), b"changed");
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
#[test]
fn injected_merge_failures_keep_old_runs() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 100);
    {
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        write_keys(&store, "a", 0..300);
        store.publish_delta().unwrap();
        write_keys(&store, "b", 0..300);
        store.publish_delta().unwrap();
        let mut state = store.write().unwrap();
        let error = store
            .fence_uncertain(&mut state, |store, state| {
                store.merge_deltas_inner(
                    state,
                    Hooks {
                        before_manifest: || Err(io::Error::other("injected before rename")),
                        before_cleanup: || Ok(()),
                    },
                )
            })
            .unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::Other);
        assert!(state.failed);
    }
    assert_eq!(
        runs_on_disk(&path).len(),
        3,
        "inputs and staged output kept"
    );
    {
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        assert_eq!(store.delta_runs().unwrap(), 2);
        assert_eq!(store.get(b"a000001").unwrap().unwrap(), b"a000001");
        let mut state = store.write().unwrap();
        let error = store
            .fence_uncertain(&mut state, |store, state| {
                store.merge_deltas_inner(
                    state,
                    Hooks {
                        before_manifest: || Ok(()),
                        before_cleanup: || Err(io::Error::other("injected before cleanup")),
                    },
                )
            })
            .unwrap_err();
        // The manifest is durable; only cleanup was skipped.
        assert_eq!(error.kind(), io::ErrorKind::InvalidData);
        assert!(!state.failed);
        assert_eq!(state.view.deltas.len(), 1);
    }
    assert_eq!(runs_on_disk(&path).len(), 4);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(store.delta_runs().unwrap(), 1);
    assert_eq!(store.get(b"b000299").unwrap().unwrap(), b"b000299");
}

#[test]
fn a_merge_beyond_the_verification_bound_publishes_nothing() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 10);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    // Two runs of 10,000 distinct keys each merge into 20,000 > 16,384.
    write_keys(&store, "a", 0..10_000);
    store.publish_delta().unwrap();
    write_keys(&store, "b", 0..10_000);
    store.publish_delta().unwrap();
    let before = runs_on_disk(&path);
    let error = store.merge_deltas().unwrap_err();
    assert_eq!(error.kind(), io::ErrorKind::InvalidInput, "{error}");
    assert_eq!(runs_on_disk(&path), before, "no output left behind");
    assert_eq!(store.delta_runs().unwrap(), 2);
    assert_eq!(store.get(b"b009999").unwrap().unwrap(), b"b009999");
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(reopened.delta_runs().unwrap(), 2);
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
