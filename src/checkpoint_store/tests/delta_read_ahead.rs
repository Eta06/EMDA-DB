use super::*;
use crate::BatchOperation;
use std::ops::ControlFlow;

fn first_hints(store: &CheckpointStore) -> usize {
    let mut count = 0;
    let mut visited = false;
    store
        .read()
        .unwrap()
        .view
        .visit_entries_with_peek(Some(b"base"), None, |key, _, peek| {
            assert_eq!(key, b"z0000");
            visited = true;
            peek(&mut |_| {
                count += 1;
                true
            });
            Ok(ControlFlow::Break(()))
        })
        .unwrap();
    assert!(visited);
    count
}

#[test]
fn hints_stop_at_resident_blocks_and_count_overlay_tombstones() {
    let (_dir, path, checkpoint, digest) = fixture();
    retry_lock(|| CheckpointStore::open(&path, &checkpoint, &digest))
        .unwrap()
        .rollover_managed(path.join("managed.emda-cp"))
        .unwrap();
    let store = retry_lock(|| CheckpointStore::open_managed_with_deltas(&path)).unwrap();
    let keys: Vec<_> = (0..650).map(|i| format!("z{i:04}").into_bytes()).collect();
    let puts: Vec<_> = keys
        .iter()
        .map(|key| BatchOperation::Put { key, value: key })
        .collect();
    store.write_batch(&puts).unwrap();
    assert_eq!(first_hints(&store), crate::log::SCAN_READ_AHEAD_MAX_PEEK);
    let deletes: Vec<_> = keys[1..649]
        .iter()
        .map(|key| BatchOperation::Delete { key })
        .collect();
    store.write_batch(&deletes).unwrap();
    assert_eq!(first_hints(&store), 0);
    assert_eq!(store.scan(Some(b"base"), None, 2).unwrap().len(), 2);
    store.write_batch(&puts).unwrap();
    store.publish_delta().unwrap();
    let first_block = {
        let state = store.read().unwrap();
        let run = &state.view.deltas[0];
        assert!(run.block_count() > 1);
        run.read_block(0).unwrap().len()
    };
    assert_eq!(first_hints(&store), first_block - 1);
    let expected: Vec<_> = keys.iter().map(|k| (k.clone(), k.clone())).collect();
    assert_eq!(store.scan(Some(b"base"), None, 1024).unwrap(), expected);

    store.write_batch(&deletes).unwrap();
    let ends = vec![expected[0].clone(), expected[649].clone()];
    assert_eq!(first_hints(&store), 0);
    assert_eq!(store.scan(Some(b"base"), None, 2).unwrap(), ends);
    store.publish_delta().unwrap();
    assert_eq!(first_hints(&store), 0);
    assert_eq!(store.scan(Some(b"base"), None, 2).unwrap(), ends);
    assert_eq!(
        store.scan(Some(&keys[0]), Some(&keys[649]), 4).unwrap(),
        vec![]
    );
}
