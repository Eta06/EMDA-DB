//! Keys-only pages obey the same poison checks as other checkpoint reads.
use super::*;

#[test]
fn a_failed_instance_rejects_key_pages() {
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("store");
    let checkpoint = root.path().join("checkpoint");
    let store = crate::Store::open(&path).unwrap();
    store.put(b"key", b"value").unwrap();
    let digest = store.checkpoint_to(&checkpoint).unwrap();
    drop(store);
    let store = CheckpointStore::open(&path, &checkpoint, &digest).unwrap();
    let page = vec![b"key".to_vec()];
    assert_eq!(store.scan_keys(b"", None, 1).unwrap(), page);

    store.append_failed.store(true, Ordering::Release);
    let error = store.scan_keys(b"", None, 1).unwrap_err();
    assert_eq!(error.to_string(), uncertain().to_string());
    store.append_failed.store(false, Ordering::Release);

    store.state.write().unwrap().failed = true;
    let error = store.scan_keys(b"", None, 1).unwrap_err();
    assert_eq!(error.to_string(), uncertain().to_string());
}
