use database_engine::Store;
use std::path::PathBuf;

fn main() {
    let output = PathBuf::from(
        std::env::args_os()
            .nth(1)
            .expect("usage: generate-encrypted-v08 <new-archive-path>"),
    );
    assert!(!output.exists(), "output already exists");
    let root = tempfile::tempdir().unwrap();
    let store = Store::open(root.path().join("source")).unwrap();
    let key: [u8; 32] = std::array::from_fn(|index| index as u8);

    store.put(b"alpha", b"superseded").unwrap();
    store.put(b"alpha", b"current").unwrap();
    store.put(b"deleted", b"historical").unwrap();
    store.delete(b"deleted").unwrap();
    store.put(b"empty", b"").unwrap();
    store.put(&[0, 255], &[0, 255, 1, 254, 0, 128]).unwrap();
    store.put(b"greeting", b"hello from v0.8.0").unwrap();

    store
        .backup_encrypted_detailed(&output, &key, Default::default())
        .unwrap();
    let log_bytes = Store::verify_encrypted_backup(&output, &key, u64::MAX).unwrap();
    println!("verified_log_bytes={log_bytes}");
}
