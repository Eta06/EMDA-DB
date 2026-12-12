// Run as an example in a clean v0.8.0 export on macOS.
use database_engine::{CheckpointStore, Store};
use std::fs;

fn main() {
    let root = fs::canonicalize(".").unwrap();
    let path = root.join("data");
    assert!(!path.exists());
    let store = Store::open(&path).unwrap();
    store.put(b"base", b"first").unwrap();
    let digest = store.checkpoint_to(root.join("seed")).unwrap();
    drop(store);
    CheckpointStore::open(&path, root.join("seed"), &digest)
        .unwrap()
        .rollover_managed(root.join("managed"))
        .unwrap();

    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    store.set_delta_quota(Some(16 << 20)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    store.set_delta_reclaim_reserve_options(true, true).unwrap();
    store.set_delta_inline_values(true).unwrap();
    store.put(b"base", b"second").unwrap();
    store.put(b"deleted", b"before").unwrap();
    store.put(b"empty", b"").unwrap();
    store.put(b"inline", &[0xab; 64]).unwrap();
    store.put(b"large", &[0xcd; 65]).unwrap();
    store.publish_delta().unwrap();
    store.fold_deltas_into_base().unwrap();
    fs::copy(path.join("checkpoint.selection"), root.join("selection-v1")).unwrap();

    store.put(b"base", b"third").unwrap();
    store.delete(b"deleted").unwrap();
    store.put(b"shadow", b"run").unwrap();
    store.put(&[0, 255], &[254, 1]).unwrap();
    store.publish_delta().unwrap();
    store.put(b"shadow", b"overlay").unwrap();
    store.put(b"suffix", b"tail").unwrap();
}
