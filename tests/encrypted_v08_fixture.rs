#![cfg(feature = "encrypted-backup")]

use database_engine::{PublicationFailure, Store};
use sha2::{Digest, Sha256};
use std::fs;

const FIXTURE: &[u8; 392] = include_bytes!("fixtures/encrypted-v08/backup.emda");
const FIXTURE_SHA256: &str = "be12fcca9d430426bfd350028e141fb488220c1c3da5faec67491b1b5925230f";
const FIXTURE_LOG_BYTES: u64 = 264;

fn expected_entries() -> Vec<(Vec<u8>, Vec<u8>)> {
    vec![
        (vec![0, 255], vec![0, 255, 1, 254, 0, 128]),
        (b"alpha".to_vec(), b"current".to_vec()),
        (b"empty".to_vec(), Vec::new()),
        (b"greeting".to_vec(), b"hello from v0.8.0".to_vec()),
    ]
}

#[test]
fn v08_encrypted_backup_verifies_restores_exact_state_and_remains_writable() {
    assert_eq!(format!("{:x}", Sha256::digest(FIXTURE)), FIXTURE_SHA256);
    let root = tempfile::tempdir().unwrap();
    let archive = root.path().join("backup.emda");
    fs::write(&archive, FIXTURE).unwrap();
    let key: [u8; 32] = std::array::from_fn(|index| index as u8);

    assert_eq!(
        Store::verify_encrypted_backup(&archive, &key, FIXTURE_LOG_BYTES).unwrap(),
        FIXTURE_LOG_BYTES
    );
    let wrong_key = [255; 32];
    let check_auth = |error: std::io::Error| {
        assert_eq!(error.kind(), std::io::ErrorKind::InvalidData);
        assert!(error.to_string().contains("authentication"), "{error}");
    };
    check_auth(Store::verify_encrypted_backup(&archive, &wrong_key, u64::MAX).unwrap_err());
    let rejected = root.path().join("rejected");
    match Store::restore_encrypted_detailed(&archive, &rejected, &wrong_key, Default::default()) {
        Err(PublicationFailure::NotPublished(error)) => check_auth(error),
        other => panic!("wrong key must fail before publication: {other:?}"),
    }
    assert!(!rejected.try_exists().unwrap());

    let destination = root.path().join("restored");
    Store::restore_encrypted_detailed(&archive, &destination, &key, Default::default()).unwrap();
    let restored = Store::open(&destination).unwrap();
    assert_eq!(restored.scan(None, None, 10).unwrap(), expected_entries());
    assert_eq!(restored.get(b"deleted").unwrap(), None);

    restored
        .put(b"written-after-restore", &[0, 1, 255])
        .unwrap();
    drop(restored);
    let reopened = Store::open(&destination).unwrap();
    let mut expected = expected_entries();
    expected.push((b"written-after-restore".to_vec(), vec![0, 1, 255]));
    assert_eq!(reopened.scan(None, None, 10).unwrap(), expected);
    assert_eq!(fs::read(archive).unwrap(), FIXTURE);
}
