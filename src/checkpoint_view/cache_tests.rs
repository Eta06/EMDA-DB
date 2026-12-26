use super::{
    BlockCache, CheckpointBlockCacheStatus, CheckpointView, MAX_CHECKPOINT_VIEW_BLOCKS, ViewOptions,
};
use std::sync::{Arc, Barrier};
use std::thread;

fn block(byte: u8, len: usize) -> Arc<[u8]> {
    vec![byte; len].into()
}

fn assert_usage(cache: &BlockCache, bytes: usize, blocks: usize) {
    let status = cache.status().unwrap();
    assert_eq!((status.cached_bytes, status.cached_blocks), (bytes, blocks));
}

#[test]
fn a_hot_block_costs_the_same_read_budget_as_an_uncached_block() {
    let tmp = tempfile::tempdir().unwrap();
    let path = tmp.path().join("store");
    let file = tmp.path().join("base");
    let store = crate::Store::open(&path).unwrap();
    store.put(b"k", b"v").unwrap();
    let digest = store.checkpoint_to(&file).unwrap();
    store.close_private_store().unwrap();
    let original = CheckpointView::open(&path, &file, &digest).unwrap();
    let file_bytes = file.metadata().unwrap().len();
    let block_bytes = original.index.blocks[0].length;

    // Opening charges the file once. Each get makes a fresh lookup, even
    // when the first lookup populated a cache large enough for this block.
    for (limit, expected) in [
        (0, (0, 0)),
        (block_bytes - 1, (0, 2)),
        (block_bytes, (1, 1)),
    ] {
        let view = CheckpointView::open_locked_with_limits(
            &path,
            &file,
            &digest,
            original.share_store_lock().unwrap(),
            ViewOptions {
                limits: Default::default(),
                point_reads: false,
                max_checkpoint_read_bytes: Some(file_bytes + 2 * u64::from(block_bytes)),
            },
        )
        .unwrap();
        view.set_block_cache_limit(usize::from(limit)).unwrap();
        for _ in 0..2 {
            assert_eq!(view.get(b"k").unwrap().as_deref(), Some(&b"v"[..]));
        }
        let status = view.block_cache_status().unwrap();
        assert_eq!((status.hits, status.misses), expected);
        let error = view
            .get_admitted(b"k", |_| panic!("exhausted budget admitted a value"))
            .unwrap_err();
        assert_eq!(error.kind(), std::io::ErrorKind::InvalidInput);
        assert!(error.to_string().contains("checkpoint read byte limit"));
    }
}

#[test]
fn cache_links_cover_the_entire_block_directory() {
    let cache = BlockCache::default();
    cache.set_limit(4).unwrap();
    let last = MAX_CHECKPOINT_VIEW_BLOCKS - 1;
    for (n, position) in [0, 65_535, 65_536, last].into_iter().enumerate() {
        cache.insert(position, block(n as u8, 1)).unwrap();
    }
    assert_usage(&cache, 4, 4);
    for (n, position) in [0, 65_535, 65_536, last].into_iter().enumerate() {
        assert_eq!(cache.get(position).unwrap(), Some(block(n as u8, 1)));
    }
    cache.set_limit(1).unwrap();
    assert_eq!(cache.get(last).unwrap(), Some(block(3, 1)));
    assert!(cache.get(65_535).unwrap().is_none());
}

#[test]
fn hits_control_eviction_order_with_mixed_block_sizes() {
    let cache = BlockCache::default();
    cache.set_limit(10).unwrap();
    cache.insert(10, block(10, 4)).unwrap();
    cache.insert(20, block(20, 2)).unwrap();
    cache.insert(30, block(30, 4)).unwrap();
    assert_usage(&cache, 10, 3);

    assert_eq!(cache.get(10).unwrap(), Some(block(10, 4)));
    cache.insert(40, block(40, 3)).unwrap();
    assert_usage(&cache, 7, 2);
    assert!(cache.get(20).unwrap().is_none());
    assert!(cache.get(30).unwrap().is_none());
    assert_eq!(cache.get(40).unwrap(), Some(block(40, 3)));
    assert_eq!(cache.get(10).unwrap(), Some(block(10, 4)));

    cache.set_limit(4).unwrap();
    assert_usage(&cache, 4, 1);
    cache.set_limit(12).unwrap();
    assert_usage(&cache, 4, 1);
    assert!(cache.get(40).unwrap().is_none());
    assert_eq!(cache.get(10).unwrap(), Some(block(10, 4)));
}

#[test]
fn evicted_blocks_are_released_when_the_last_reader_drops() {
    let cache = BlockCache::default();
    cache.set_limit(2).unwrap();
    cache.insert(0, block(10, 1)).unwrap();
    cache.insert(1, block(20, 1)).unwrap();
    let newest = cache.get(1).unwrap().unwrap();
    let newest_weak = Arc::downgrade(&newest);
    let promoted = cache.get(0).unwrap().unwrap();
    let promoted_weak = Arc::downgrade(&promoted);

    cache.insert(2, block(30, 1)).unwrap();
    assert!(cache.get(1).unwrap().is_none());
    assert_eq!(newest.as_ref(), &[20]);
    drop(newest);
    assert!(newest_weak.upgrade().is_none());

    cache.set_limit(1).unwrap();
    assert!(cache.get(0).unwrap().is_none());
    assert_eq!(promoted.as_ref(), &[10]);
    drop(promoted);
    assert!(promoted_weak.upgrade().is_none());

    let remaining = cache.get(2).unwrap().unwrap();
    let remaining_weak = Arc::downgrade(&remaining);
    cache.set_limit(0).unwrap();
    assert_eq!(remaining.as_ref(), &[30]);
    drop(remaining);
    assert!(remaining_weak.upgrade().is_none());
}

#[test]
fn duplicate_fills_preserve_the_original_block_and_its_recency() {
    let cache = BlockCache::default();
    cache.set_limit(6).unwrap();
    cache.insert(0, block(10, 2)).unwrap();
    let held = cache.get(0).unwrap().unwrap();

    cache.insert(0, block(99, 5)).unwrap();
    assert!(Arc::ptr_eq(&held, &cache.get(0).unwrap().unwrap()));

    cache.insert(1, block(20, 4)).unwrap();
    let before_fill = cache.status().unwrap();
    cache.insert(0, block(99, 5)).unwrap();
    cache.insert(2, block(30, 7)).unwrap();
    assert_eq!(cache.status().unwrap(), before_fill);

    cache.insert(2, block(30, 2)).unwrap();
    assert_usage(&cache, 6, 2);
    assert!(cache.get(0).unwrap().is_none());
    assert_eq!(cache.get(1).unwrap(), Some(block(20, 4)));

    cache.insert(0, block(40, 2)).unwrap();
    assert_eq!(cache.get(0).unwrap(), Some(block(40, 2)));
    assert_eq!(held.as_ref(), &[10, 10]);
}

#[test]
fn late_fills_honor_the_reduced_limit_without_evicting_resident_blocks() {
    let cache = BlockCache::default();
    cache.set_limit(8).unwrap();
    cache.insert(1, block(1, 3)).unwrap();

    // A reader has missed and is verifying its block outside the lock.
    assert!(cache.get(2).unwrap().is_none());
    let pending = block(2, 5);
    cache.set_limit(3).unwrap();
    let reduced = cache.status().unwrap();
    cache.insert(2, Arc::clone(&pending)).unwrap();
    assert_eq!(cache.status().unwrap(), reduced);
    let resident = cache.get(1).unwrap().unwrap();
    assert_eq!(resident.as_ref(), &[1; 3]);

    // Rollover disables the old cache while its readers can still use their bytes.
    cache.set_limit(0).unwrap();
    cache.insert(2, Arc::clone(&pending)).unwrap();
    cache.set_limit(8).unwrap();
    assert_usage(&cache, 0, 0);
    assert_eq!(resident.as_ref(), &[1; 3]);
    assert_eq!(pending.as_ref(), &[2; 5]);
}

#[test]
fn disabling_clears_blocks_and_pauses_lookup_counters() {
    let cache = BlockCache::default();
    cache.insert(0, block(10, 3)).unwrap();
    assert!(cache.get(0).unwrap().is_none());
    assert_eq!(
        cache.status().unwrap(),
        CheckpointBlockCacheStatus::default()
    );

    cache.set_limit(3).unwrap();
    assert!(cache.get(0).unwrap().is_none());
    cache.insert(0, block(10, 3)).unwrap();
    assert_eq!(cache.get(0).unwrap(), Some(block(10, 3)));
    cache.set_limit(0).unwrap();
    cache.insert(1, block(20, 1)).unwrap();
    assert!(cache.get(0).unwrap().is_none());
    assert!(cache.get(1).unwrap().is_none());
    assert_eq!(
        cache.status().unwrap(),
        CheckpointBlockCacheStatus {
            hits: 1,
            misses: 1,
            ..CheckpointBlockCacheStatus::default()
        }
    );

    cache.set_limit(3).unwrap();
    assert!(cache.get(0).unwrap().is_none());
    assert!(cache.get(1).unwrap().is_none());
    let status = cache.status().unwrap();
    assert_eq!((status.hits, status.misses), (1, 3));
}

#[test]
fn matches_a_linear_lru_model() {
    let cache = BlockCache::default();
    let mut expected = CheckpointBlockCacheStatus::default();
    let mut entries: Vec<(usize, Arc<[u8]>)> = Vec::new();
    let mut random = 0x1234_5678_u32;

    for step in 0..4096 {
        random = random.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
        let position = (random >> 16) as usize % 12;
        let index = entries.iter().position(|(key, _)| *key == position);

        match random >> 28 {
            0..=7 => {
                let bytes = match index {
                    Some(index) => {
                        expected.hits += 1;
                        let entry = entries.remove(index);
                        let bytes = Arc::clone(&entry.1);
                        entries.push(entry);
                        Some(bytes)
                    }
                    None => {
                        expected.misses += u64::from(expected.limit_bytes != 0);
                        None
                    }
                };
                assert_eq!(cache.get(position).unwrap(), bytes, "lookup at step {step}");
            }
            8..=14 => {
                let bytes = block((random >> 8) as u8, 1 + (random >> 8) as usize % 17);
                cache.insert(position, Arc::clone(&bytes)).unwrap();
                if index.is_none() && bytes.len() <= expected.limit_bytes {
                    entries.push((position, bytes));
                }
            }
            _ => {
                expected.limit_bytes = (random >> 8) as usize % 43;
                cache.set_limit(expected.limit_bytes).unwrap();
            }
        }

        while entries.iter().map(|(_, bytes)| bytes.len()).sum::<usize>() > expected.limit_bytes {
            entries.remove(0);
        }
        expected.cached_bytes = entries.iter().map(|(_, bytes)| bytes.len()).sum();
        expected.cached_blocks = entries.len();
        assert_eq!(cache.status().unwrap(), expected, "status at step {step}");
    }
}

#[test]
fn concurrent_fills_respect_limit_changes() {
    let cache = BlockCache::default();
    let start = Barrier::new(3);
    thread::scope(|scope| {
        for _ in 0..2 {
            scope.spawn(|| {
                start.wait();
                for position in (0..8).cycle().take(512) {
                    let bytes = block(position as u8, position + 3);
                    cache.insert(position, Arc::clone(&bytes)).unwrap();
                    if let Some(cached) = cache.get(position).unwrap() {
                        assert_eq!(cached, bytes);
                    }
                }
            });
        }

        start.wait();
        for limit in [0, 7, 12, 24].into_iter().cycle().take(256) {
            cache.set_limit(limit).unwrap();
            let status = cache.status().unwrap();
            assert_eq!(status.limit_bytes, limit);
            assert!(status.cached_bytes <= limit, "{status:?}");
            if limit == 0 {
                assert_eq!(status.cached_blocks, 0);
            }
        }
    });

    let status = cache.status().unwrap();
    let retained: Vec<_> = (0..8)
        .filter_map(|position| cache.get(position).unwrap())
        .collect();
    assert_eq!(status.cached_blocks, retained.len());
    assert_eq!(
        status.cached_bytes,
        retained.iter().map(|bytes| bytes.len()).sum::<usize>()
    );
    assert!(status.cached_bytes <= status.limit_bytes, "{status:?}");
}
