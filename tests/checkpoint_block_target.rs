//! The experimental reader-side block target (`EMDA_PROBE_CHECKPOINT_BLOCK_BYTES`)
//! keeps lookups and scans exact with mixed key lengths, and falls back to the
//! 32 KiB layout when the request does not fit the configured `max_blocks`.
//! The probe is read once per process, so this binary holds one test.
use database_engine::{
    BatchOperation, CheckpointStore, CheckpointView, CheckpointViewLimits,
    MAX_CHECKPOINT_VIEW_BLOCK_BYTES, MAX_CHECKPOINT_VIEW_FILE_BYTES, Store,
};
use std::collections::BTreeMap;
use std::io::ErrorKind;

struct Rng(u64);
impl Rng {
    fn next(&mut self, n: u64) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0 % n
    }
    fn key(&mut self) -> Vec<u8> {
        let len = [1, 2, 7, 16, 33, 100, 500, 1023, 1024][self.next(9) as usize];
        (0..len).map(|_| self.next(4) as u8 + b'a').collect()
    }
}

fn check_reads(
    model: &BTreeMap<Vec<u8>, Vec<u8>>,
    probes: &[Vec<u8>],
    get: impl Fn(&[u8]) -> Option<Vec<u8>>,
    scan: impl Fn(Option<&[u8]>, Option<&[u8]>, usize) -> Vec<(Vec<u8>, Vec<u8>)>,
) {
    for (key, value) in model {
        assert_eq!(get(key).as_ref(), Some(value));
    }
    for probe in probes {
        assert_eq!(get(probe), model.get(probe).cloned());
    }
    // Range bounds at, between and outside stored keys.
    let keys: Vec<&Vec<u8>> = model.keys().collect();
    let mut rng = Rng(0x7777);
    for round in 0..300 {
        let pick = |rng: &mut Rng| -> Vec<u8> {
            match rng.next(3) {
                0 => keys[rng.next(keys.len() as u64) as usize].clone(),
                1 => probes[rng.next(probes.len() as u64) as usize].clone(),
                _ => {
                    let mut k = keys[rng.next(keys.len() as u64) as usize].clone();
                    // A bound between stored keys, within the key size limit.
                    if k.len() < 1024 {
                        k.push(0);
                    } else {
                        k.truncate(1023);
                    }
                    k
                }
            }
        };
        let after = (round % 5 != 0).then(|| pick(&mut rng));
        let before = (round % 7 != 0).then(|| pick(&mut rng));
        let limit = [1, 3, 64, 1024][rng.next(4) as usize];
        let expected: Vec<(Vec<u8>, Vec<u8>)> = model
            .iter()
            .filter(|(k, _)| after.as_ref().is_none_or(|a| *k > a))
            .filter(|(k, _)| before.as_ref().is_none_or(|b| *k < b))
            .take(limit)
            .map(|(k, v)| (k.clone(), v.clone()))
            .collect();
        let got = if matches!((&after, &before), (Some(a), Some(b)) if a >= b) {
            Vec::new()
        } else {
            scan(after.as_deref(), before.as_deref(), limit)
        };
        assert_eq!(
            got, expected,
            "after={after:?} before={before:?} limit={limit}"
        );
    }
}

#[test]
fn small_block_target_is_exact_and_respects_max_blocks() {
    // SAFETY: set before any checkpoint is opened, and this binary runs one test.
    unsafe {
        std::env::set_var("EMDA_PROBE_CHECKPOINT_BLOCK_BYTES", "4096");
        std::env::set_var("EMDA_PROBE_INLINE_VALUE_BYTES", "1024");
    }
    inline_entries_use_the_large_block_fallback();
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("store");
    let checkpoint = root.path().join("checkpoint");
    let mut rng = Rng(0x1234_5678);
    let mut model = BTreeMap::new();
    let store = Store::open(&path).unwrap();
    for _ in 0..12 {
        let pairs: Vec<(Vec<u8>, Vec<u8>)> = (0..500)
            .map(|i| (rng.key(), format!("v{i}-{}", rng.next(1000)).into_bytes()))
            .collect();
        let ops: Vec<_> = pairs
            .iter()
            .map(|(key, value)| BatchOperation::Put { key, value })
            .collect();
        store.write_batch(&ops).unwrap();
        model.extend(pairs);
    }
    let deleted: Vec<Vec<u8>> = model.keys().step_by(7).cloned().collect();
    for key in &deleted {
        store.delete(key).unwrap();
        model.remove(key);
    }
    let digest = store.checkpoint_to(&checkpoint).unwrap();
    drop(store);
    let file_bytes = std::fs::metadata(&checkpoint).unwrap().len();
    let mut probes: Vec<Vec<u8>> = (0..500).map(|_| rng.key()).collect();
    probes.extend(deleted);

    // Writable store: the requested target is effective and reads are exact.
    let writable = CheckpointStore::open(&path, &checkpoint, &digest).unwrap();
    let status = writable.checkpoint_memory_status().unwrap();
    assert_eq!(status.requested_block_bytes, 4096);
    assert_eq!(status.effective_block_bytes, 4096);
    assert!(status.blocks as u64 >= file_bytes / 4096, "{status:?}");
    check_reads(
        &model,
        &probes,
        |k| writable.get(k).unwrap(),
        |a, b, l| writable.scan(a, b, l).unwrap(),
    );
    // A cold engine cache gives the same answers.
    writable.set_checkpoint_block_cache_limit(0).unwrap();
    check_reads(
        &model,
        &probes,
        |k| writable.get(k).unwrap(),
        |a, b, l| writable.scan(a, b, l).unwrap(),
    );
    drop(writable);

    // A configured directory too small for 4 KiB blocks falls back to the
    // 32 KiB layout, still within the configured limit.
    let max_entry = 18 + 1024;
    let too_small = (file_bytes.div_ceil(4096 - max_entry) - 1) as usize;
    let limits = CheckpointViewLimits {
        max_file_bytes: MAX_CHECKPOINT_VIEW_FILE_BYTES,
        max_blocks: too_small,
    };
    let view = CheckpointView::open_with_limits(&path, &checkpoint, &digest, limits).unwrap();
    assert!(view.block_count() <= too_small);
    assert!(
        view.block_count() < (file_bytes / 4096) as usize,
        "expected the 32 KiB fallback, got {} blocks for {file_bytes} bytes",
        view.block_count()
    );
    check_reads(
        &model,
        &probes,
        |k| view.get(k).unwrap(),
        |a, b, l| view.scan(a, b, l).unwrap(),
    );
    let fallback_blocks = view.block_count();
    drop(view);

    // Below what even 32 KiB blocks need, opening is refused as before.
    assert!(file_bytes > MAX_CHECKPOINT_VIEW_BLOCK_BYTES as u64);
    let limits = CheckpointViewLimits {
        max_file_bytes: MAX_CHECKPOINT_VIEW_FILE_BYTES,
        max_blocks: fallback_blocks - 1,
    };
    let error = CheckpointView::open_with_limits(&path, &checkpoint, &digest, limits)
        .err()
        .expect("too few blocks must be refused");
    assert_eq!(error.kind(), ErrorKind::InvalidInput);
}

// Four 2,066-byte entries need four 4 KiB blocks even though the
// old key-only packing estimate predicted just three.
fn inline_entries_use_the_large_block_fallback() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("store");
    let initial = dir.path().join("initial");
    let store = Store::open(&path).unwrap();
    let digest = store.checkpoint_to(&initial).unwrap();
    drop(store);
    CheckpointStore::open(&path, initial, &digest)
        .unwrap()
        .rollover_managed(path.join("managed.emda-cp"))
        .unwrap();
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    store.set_delta_quota(Some(1 << 24)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    store.set_delta_inline_values(true).unwrap();
    for n in 1..=4 {
        store.put(&[n; 1024], &[n; 1024]).unwrap();
    }
    store.publish_delta().unwrap();
    store.fold_deltas_into_base().unwrap();
    assert_eq!(store.audit_delta_inline_values().unwrap(), 4);
    drop(store);
    let base = std::fs::read_dir(&path)
        .unwrap()
        .map(|e| e.unwrap().path())
        .find(|p| p.extension().is_some_and(|x| x == "emda-base"))
        .unwrap();
    let bytes = std::fs::read(&base).unwrap();
    let digest = bytes[bytes.len() - 32..].try_into().unwrap();
    let limits = CheckpointViewLimits {
        max_blocks: 3,
        ..Default::default()
    };
    let view = CheckpointView::open_with_limits(&path, &base, &digest, limits).unwrap();
    assert_eq!(view.block_count(), 1);
    for n in 1..=4 {
        assert_eq!(view.get(&[n; 1024]).unwrap(), Some(vec![n; 1024]));
    }
}
