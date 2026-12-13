#[cfg(test)]
#[test]
fn page_group_probe() {
    use std::os::unix::fs::FileExt;
    let tmp = tempfile::tempdir().unwrap();
    let path = tmp.path().join("store");
    let file = tmp.path().join("base");
    let store = crate::Store::open(&path).unwrap();
    let keys: Vec<_> = (0..600u16)
        .map(|i| {
            let mut k = vec![0; 260 + usize::from(i) % 765];
            let end = k.len();
            k[end - 2..].copy_from_slice(&i.to_be_bytes());
            k
        })
        .collect();
    let ops: Vec<_> = keys
        .iter()
        .map(|k| crate::BatchOperation::Put { key: k, value: k })
        .collect();
    store.write_batch(&ops).unwrap();
    let digest = store.checkpoint_to(&file).unwrap();
    store.close_private_store().unwrap();
    let view = CheckpointView::open(&path, &file, &digest).unwrap();
    let pages = file.metadata().unwrap().len().div_ceil(4096) as usize;
    assert!(view.block_count() > pages && view.block_count() <= pages * 2);
    let mut crossing = 0;
    for b in &view.index.blocks {
        if b.offset / 4096 != (b.offset + u64::from(b.length) - 1) / 4096 {
            crossing += 1;
            let mut block = Vec::new();
            view.read_block(b, &mut block).unwrap();
            let mut it = BlockCursor::new(&block, view.prefix);
            assert!(it.next_entry().unwrap().is_some());
            assert!(it.next_entry().unwrap().is_none());
        }
    }
    assert!(crossing > 20);
    for k in &keys {
        assert_eq!(view.get(k).unwrap().as_ref(), Some(k));
    }
    let n = view.block_count();
    drop(view);
    let limits = CheckpointViewLimits {
        max_blocks: pages * 2 - 1,
        ..Default::default()
    };
    let view = CheckpointView::open_with_limits(&path, &file, &digest, limits).unwrap();
    assert!(view.block_count() < n);
    assert_eq!(view.scan(None, None, 1024).unwrap().len(), keys.len());
    drop(view);
    let view = CheckpointView::open(&path, &file, &digest).unwrap();
    view.set_block_cache_limit(0).unwrap();
    let b = view
        .index
        .blocks
        .iter()
        .find(|b| b.offset / 4096 != (b.offset + u64::from(b.length) - 1) / 4096)
        .unwrap();
    let disk = std::fs::OpenOptions::new().write(true).open(&file).unwrap();
    disk.write_all_at(&[1], b.offset + 2).unwrap();
    assert_eq!(
        view.scan(None, None, 1024).unwrap_err().kind(),
        io::ErrorKind::InvalidData
    );
}
