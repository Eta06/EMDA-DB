#[test]
fn measure_stop_after_capture() {
    let root = tempfile::tempdir().unwrap();
    let path = managed(root.path(), 1);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    let value = vec![7; 8 << 20];
    for _ in 0..7 {
        store.put(b"hot", &value).unwrap();
    }
    for run in 0..10 {
        let when = std::cell::Cell::new(None);
        let published = store
            .overlap(
                || when.get().is_some(),
                || when.set(Some(std::time::Instant::now())),
            )
            .unwrap();
        let ns = when.get().unwrap().elapsed().as_nanos();
        assert!(!published);
        assert!(runs_on_disk(&path).is_empty());
        println!("STOP {run} {ns}");
    }
    assert!(store.overlap(|| false, || {}).unwrap());
    drop(store);
    let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    assert_eq!(reopened.get(b"hot").unwrap(), Some(value));
}
