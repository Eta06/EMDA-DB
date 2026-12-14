use database_engine::{CheckpointStore, Store};
use std::fs;
use std::os::unix::fs::FileExt;
use std::path::Path;

fn main() {
    let root = Path::new("historical");
    fs::create_dir(root).unwrap();
    let path = root.join("data");
    let store = Store::open(&path).unwrap();
    store.put(b"key", b"historical").unwrap();
    store.put(b"key", b"current").unwrap();
    let digest = store.checkpoint_to(root.join("initial")).unwrap();
    drop(store);
    let checkpoint = CheckpointStore::open(&path, root.join("initial"), &digest).unwrap();
    checkpoint.rollover_managed(root.join("managed")).unwrap();
    drop(checkpoint);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let log_path = path.join("records.log");
    let bytes = fs::read(&log_path).unwrap();
    let at = bytes.windows(10).position(|v| v == b"historical").unwrap();
    let log = fs::OpenOptions::new().write(true).open(log_path).unwrap();
    log.write_all_at(&[bytes[at] ^ 1], at as u64).unwrap();
    log.sync_all().unwrap();
    store.put(b"added", b"value").unwrap();
    store.publish_delta().unwrap();
    store.fold_deltas_into_base().unwrap();
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(reopened.get(b"key").unwrap().unwrap(), b"current");
    assert_eq!(reopened.get(b"added").unwrap().unwrap(), b"value");
}
