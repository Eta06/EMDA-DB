//! Experimental delta runs: publication, lookups, scans and reopen match a
//! model; base-only open paths refuse a manifest with runs; damaged runs fail
//! closed; and the documented prefix-verification difference holds.
use database_engine::{BatchOperation, CheckpointStore, Store};
use std::collections::BTreeMap;
use std::io::{ErrorKind, Seek, SeekFrom, Write};
use std::path::Path;

type Model = BTreeMap<Vec<u8>, Vec<u8>>;

fn key(n: u64) -> Vec<u8> {
    format!("key-{:08}", n.wrapping_mul(2_654_435_761) % 100_000_000).into_bytes()
}

/// A managed store with `count` base keys, opened in delta mode.
fn managed(root: &Path, count: u64) -> (std::path::PathBuf, Model) {
    let path = root.join("store");
    let store = Store::open(&path).unwrap();
    let mut model = Model::new();
    let keys: Vec<_> = (0..count).map(key).collect();
    let values: Vec<_> = (0..count)
        .map(|n| format!("base-{n}").into_bytes())
        .collect();
    for (chunk_keys, chunk_values) in keys.chunks(500).zip(values.chunks(500)) {
        let ops: Vec<_> = chunk_keys
            .iter()
            .zip(chunk_values)
            .map(|(key, value)| BatchOperation::Put { key, value })
            .collect();
        store.write_batch(&ops).unwrap();
    }
    model.extend(keys.into_iter().zip(values));
    let digest = store.checkpoint_to(root.join("initial")).unwrap();
    drop(store);
    let checkpoint = CheckpointStore::open(&path, root.join("initial"), &digest).unwrap();
    checkpoint.rollover_managed(root.join("managed")).unwrap();
    drop(checkpoint);
    (path, model)
}

fn check(store: &CheckpointStore, model: &Model, probes: &[Vec<u8>]) {
    // Point reads through the base, runs and overlay for every 16th key; the
    // full ordered scan below compares every key and value exactly.
    for (key, value) in model.iter().step_by(16) {
        assert_eq!(store.get(key).unwrap().as_ref(), Some(value), "{key:?}");
    }
    for probe in probes {
        assert_eq!(store.get(probe).unwrap(), model.get(probe).cloned());
    }
    // Full ordered scan in pages, and bounded windows.
    let mut after: Option<Vec<u8>> = None;
    let mut scanned = Vec::new();
    loop {
        let page = store.scan(after.as_deref(), None, 97).unwrap();
        if page.is_empty() {
            break;
        }
        after = Some(page.last().unwrap().0.clone());
        scanned.extend(page);
    }
    let expected: Vec<_> = model.iter().map(|(k, v)| (k.clone(), v.clone())).collect();
    assert_eq!(scanned, expected);
    let keys: Vec<&Vec<u8>> = model.keys().collect();
    for (i, j) in [(0, 5), (3, 40), (10, 11), (keys.len() / 2, keys.len() - 1)] {
        let (a, b) = (keys[i.min(keys.len() - 1)], keys[j.min(keys.len() - 1)]);
        let got = store.scan(Some(a), Some(b), 1024).unwrap();
        let want: Vec<_> = model
            .range::<Vec<u8>, _>((std::ops::Bound::Excluded(a), std::ops::Bound::Excluded(b)))
            .take(1024)
            .map(|(k, v)| (k.clone(), v.clone()))
            .collect();
        assert!(got == want, "window {i}..{j} differs");
    }
}

/// Puts, rewrites and deletes across several runs, including keys that
/// change again in later runs and deletes of keys from older runs.
fn mutate(store: &CheckpointStore, model: &mut Model, round: u64, probes: &mut Vec<Vec<u8>>) {
    for n in 0..300 {
        let k = key(round * 1_000 + n);
        let v = format!("r{round}-{n}").into_bytes();
        store.put(&k, &v).unwrap();
        model.insert(k, v);
    }
    // Rewrite base keys and keys from the previous round.
    for n in (0..200).step_by(3) {
        let k = key(n);
        let v = format!("rewrite{round}-{n}").into_bytes();
        store.put(&k, &v).unwrap();
        model.insert(k, v);
        if round > 0 {
            let old = key((round - 1) * 1_000 + n);
            store.delete(&old).unwrap();
            model.remove(&old);
            probes.push(old);
        }
    }
    for n in (1..200).step_by(7) {
        let k = key(n);
        store.delete(&k).unwrap();
        model.remove(&k);
        probes.push(k);
    }
    // A key deleted and written again in the same run.
    let k = key(round * 1_000 + 5);
    store.delete(&k).unwrap();
    store.put(&k, b"again").unwrap();
    model.insert(k, b"again".to_vec());
}

#[test]
fn delta_runs_match_the_model_across_reopen() {
    let root = tempfile::tempdir().unwrap();
    let (path, mut model) = managed(root.path(), 2_000);
    let mut probes: Vec<Vec<u8>> = (90_000..90_050).map(key).collect();
    {
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        check(&store, &model, &probes);
        for round in 0..4 {
            mutate(&store, &mut model, round, &mut probes);
            store.publish_delta().unwrap();
            assert_eq!(store.delta_runs().unwrap(), round as usize + 1);
            check(&store, &model, &probes);
        }
        // Changes after the newest run stay in the overlay.
        mutate(&store, &mut model, 4, &mut probes);
        check(&store, &model, &probes);
        // A fifth run fits the chain.
        store.publish_delta().unwrap();
        assert_eq!(store.delta_runs().unwrap(), 5);
        check(&store, &model, &probes);
    }
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(store.delta_runs().unwrap(), 5);
    check(&store, &model, &probes);
    drop(store);
    // Base-only paths refuse the manifest instead of opening the base alone.
    let error = CheckpointStore::open_managed(&path).err().unwrap();
    assert!(error.to_string().contains("delta runs"), "{error}");
    let opened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    // A full rollover does not understand runs yet: it refuses, reporting
    // the selection as changed, and publishes nothing.
    assert!(opened.rollover_managed(root.path().join("full")).is_err());
    assert!(!root.path().join("full").exists());
    drop(opened);
    // The refused rollover changed nothing.
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(store.delta_runs().unwrap(), 5);
    check(&store, &model, &probes);
}

#[test]
fn an_empty_overlay_publishes_nothing() {
    let root = tempfile::tempdir().unwrap();
    let (path, model) = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(
        store.publish_delta().unwrap_err().kind(),
        ErrorKind::InvalidInput
    );
    assert_eq!(store.delta_runs().unwrap(), 0);
    check(&store, &model, &[]);
    drop(store);
    // Without runs the manifest stays V1 and the normal open works.
    CheckpointStore::open_managed(&path).unwrap();
}

#[test]
fn automatic_rollover_publishes_runs_in_delta_mode() {
    let root = tempfile::tempdir().unwrap();
    let (path, mut model) = managed(root.path(), 1_000);
    {
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        // 40,000 distinct keys exceed the 16,384-key overlay twice.
        for start in (0..40_000u64).step_by(1_000) {
            let keys: Vec<_> = (start..start + 1_000).map(|n| key(500_000 + n)).collect();
            let values: Vec<_> = (start..start + 1_000)
                .map(|n| n.to_le_bytes().to_vec())
                .collect();
            let ops: Vec<_> = keys
                .iter()
                .zip(&values)
                .map(|(key, value)| BatchOperation::Put { key, value })
                .collect();
            store.write_batch(&ops).unwrap();
            model.extend(keys.into_iter().zip(values));
        }
        assert_eq!(store.delta_runs().unwrap(), 2);
        check(&store, &model, &[]);
    }
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(store.delta_runs().unwrap(), 2);
    check(&store, &model, &[]);
}

fn delta_files(path: &Path) -> Vec<std::path::PathBuf> {
    let mut files: Vec<_> = std::fs::read_dir(path)
        .unwrap()
        .map(|entry| entry.unwrap().path())
        .filter(|p| p.extension().is_some_and(|e| e == "emda-run"))
        .collect();
    files.sort();
    files
}

#[test]
fn a_damaged_or_missing_run_fails_the_open_without_falling_back() {
    let root = tempfile::tempdir().unwrap();
    let (path, mut model) = managed(root.path(), 500);
    {
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        mutate(&store, &mut model, 0, &mut Vec::new());
        store.publish_delta().unwrap();
    }
    let run = delta_files(&path).pop().unwrap();
    let original = std::fs::read(&run).unwrap();
    for index in [0, 20, 100, original.len() / 2, original.len() - 1] {
        let mut damaged = original.clone();
        damaged[index] ^= 0x40;
        std::fs::write(&run, &damaged).unwrap();
        let error = CheckpointStore::open_managed_with_deltas(&path)
            .err()
            .unwrap();
        assert_eq!(error.kind(), ErrorKind::InvalidData, "{index}: {error}");
    }
    std::fs::write(&run, &original[..original.len() - 1]).unwrap();
    assert!(CheckpointStore::open_managed_with_deltas(&path).is_err());
    std::fs::remove_file(&run).unwrap();
    assert!(CheckpointStore::open_managed_with_deltas(&path).is_err());
    std::fs::write(&run, &original).unwrap();
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    check(&store, &model, &[]);
}

/// The documented difference: a delta publication does not reread the
/// covered log prefix, so damage to it after open is not detected when the
/// run is published, and the next open refuses the store.
#[test]
fn prefix_damage_after_open_is_detected_at_the_next_open() {
    let root = tempfile::tempdir().unwrap();
    let (path, mut model) = managed(root.path(), 500);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let log = path.join("records.log");
    let mut file = std::fs::OpenOptions::new().write(true).open(&log).unwrap();
    file.seek(SeekFrom::Start(200)).unwrap();
    let mut byte = [0u8; 1];
    {
        use std::os::unix::fs::FileExt;
        std::fs::File::open(&log)
            .unwrap()
            .read_exact_at(&mut byte, 200)
            .unwrap();
    }
    file.write_all(&[byte[0] ^ 0xff]).unwrap();
    file.sync_all().unwrap();
    mutate(&store, &mut model, 0, &mut Vec::new());
    store.publish_delta().unwrap();
    drop(store);
    assert!(CheckpointStore::open_managed_with_deltas(&path).is_err());
}

#[test]
fn a_full_chain_refuses_the_write_before_appending_it() {
    let root = tempfile::tempdir().unwrap();
    let (path, mut model) = managed(root.path(), 100);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let mut next = 0u64;
    let mut write = |store: &CheckpointStore, model: &mut Model| {
        let keys: Vec<_> = (next..next + 1_000).map(|n| key(700_000 + n)).collect();
        let values: Vec<_> = (next..next + 1_000)
            .map(|n| n.to_le_bytes().to_vec())
            .collect();
        next += 1_000;
        let ops: Vec<_> = keys
            .iter()
            .zip(&values)
            .map(|(key, value)| BatchOperation::Put { key, value })
            .collect();
        let result = store.write_batch(&ops);
        if result.is_ok() {
            model.extend(keys.into_iter().zip(values));
        }
        result
    };
    // Without maintenance the chain fills at its run limit.
    while store.delta_runs().unwrap() < 10 {
        write(&store, &mut model).unwrap();
    }
    let error = loop {
        let log_before = std::fs::metadata(path.join("records.log")).unwrap().len();
        match write(&store, &mut model) {
            Ok(()) => continue,
            Err(error) => {
                // Refused before the append: the log did not grow.
                let log_after = std::fs::metadata(path.join("records.log")).unwrap().len();
                assert_eq!(log_before, log_after);
                break error;
            }
        }
    };
    assert_eq!(error.kind(), ErrorKind::StorageFull, "{error}");
    assert_eq!(store.delta_runs().unwrap(), 10);
    // The handle still serves every acknowledged write.
    check(&store, &model, &[key(700_000 + next - 1)]);
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    check(&reopened, &model, &[key(700_000 + next - 1)]);
}

#[test]
fn large_publications_extend_the_verified_prefix_and_reject_damaged_values() {
    let root = tempfile::tempdir().unwrap();
    let (path, _) = managed(root.path(), 2);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let value = vec![0x57; (8 << 20) + 7];
    for round in 0..2 {
        store.put(b"large", &value).unwrap();
        store.put(b"overwritten", &value).unwrap();
        // Replay the last key twice, then jump back to a proper prefix.
        store.put(b"overwritten", &[round]).unwrap();
        store.put(b"over", b"temporary").unwrap();
        store.put(b"over\0", &[round]).unwrap();
        store.delete(b"over").unwrap();
        store.publish_delta().unwrap();
    }
    drop(store);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(store.get(b"large").unwrap().unwrap(), value);
    assert_eq!(store.get(b"overwritten").unwrap().unwrap(), [1]);
    assert_eq!(store.get(b"over").unwrap(), None);
    assert_eq!(store.get(b"over\0").unwrap().unwrap(), [1]);
    let mut log = std::fs::OpenOptions::new()
        .write(true)
        .open(path.join("records.log"))
        .unwrap();
    let start = log.metadata().unwrap().len();
    store.put(b"large", &value).unwrap();
    store.put(b"large", &value).unwrap();
    log.seek(SeekFrom::Start(start + 100_000)).unwrap();
    log.write_all(&[0]).unwrap();
    assert_eq!(
        store.publish_delta().unwrap_err().kind(),
        ErrorKind::InvalidData
    );
}
