//! Documents, SQL and KV written by v0.9.0. See fixtures/mixed-v09.
//!
//! Reading the frozen bytes covers upgrades. Writing the same workload and
//! comparing the bytes covers rollback for those operations, since v0.9.0
//! wrote and read exactly these files.
use database_engine::{CheckpointStore, Store};
use sha2::{Digest, Sha256};
use std::fs;
use std::path::{Path, PathBuf};

#[path = "fixtures/selection_paths.rs"]
mod selection_paths;
#[path = "fixtures/mixed-v09/workload.rs"]
mod workload;

const ORDINARY: [&[u8]; 2] = [
    include_bytes!("fixtures/mixed-v09/ordinary.log"),
    include_bytes!("fixtures/mixed-v09/ordinary.state"),
];
const ECONOMY: [&[u8]; 2] = [
    include_bytes!("fixtures/mixed-v09/economy.log"),
    include_bytes!("fixtures/mixed-v09/economy.state"),
];
const BASE: &[u8] = include_bytes!("fixtures/mixed-v09/base.bin");
const RUN: &[u8] = include_bytes!("fixtures/mixed-v09/run.bin");
const SELECTION: &[u8] = include_bytes!("fixtures/mixed-v09/selection.bin");
const NATIVE: [&[u8]; 2] = [
    include_bytes!("fixtures/mixed-v09/native.log"),
    include_bytes!("fixtures/mixed-v09/native.state"),
];

// The logs after v0.9.0 ran `workload::advance` on its own files.
const ADVANCED_ORDINARY: &str = "1464ffe5995b5c9b95851241673d8e517f7c74f4354172807669a510bcc517e2";
const ADVANCED_ECONOMY: &str = "dafd46a926620594ebfed4b20200995e56364887de71e8f5f3ff0c48a9492e85";

fn install(path: &Path, files: [&[u8]; 2]) {
    fs::create_dir(path).unwrap();
    fs::write(path.join("records.log"), files[0]).unwrap();
    fs::write(path.join("commit.state"), files[1]).unwrap();
    // Every released store directory holds this empty file. Managed opens need it.
    fs::write(path.join("store.lock"), []).unwrap();
}

fn assert_unchanged(path: &Path, files: [&[u8]; 2]) {
    assert!(fs::read(path.join("records.log")).unwrap() == files[0]);
    assert!(fs::read(path.join("commit.state")).unwrap() == files[1]);
}

fn restore(root: &Path) -> PathBuf {
    let root = root.canonicalize().unwrap();
    install(&root.join("ordinary"), ORDINARY);
    let economy = root.join("economy");
    install(&economy, ECONOMY);
    let mut files = [BASE, RUN].into_iter();
    let selection = selection_paths::rebase(SELECTION, |old| {
        let target = economy.join(old.file_name().unwrap());
        fs::write(&target, files.next().unwrap()).unwrap();
        target
    });
    assert!(files.next().is_none());
    fs::write(economy.join("checkpoint.selection"), selection).unwrap();
    root
}

fn log_digest(store: &Path) -> String {
    format!(
        "{:x}",
        Sha256::digest(fs::read(store.join("records.log")).unwrap())
    )
}

#[test]
fn reads_and_rejected_edits_leave_released_files_unchanged() {
    let temp = tempfile::tempdir().unwrap();
    let root = restore(temp.path());
    let selection = fs::read(root.join("economy/checkpoint.selection")).unwrap();
    workload::check(&root, false);
    assert_unchanged(&root.join("ordinary"), ORDINARY);
    assert_unchanged(&root.join("economy"), ECONOMY);
    assert_eq!(
        fs::read(root.join("economy/checkpoint.selection")).unwrap(),
        selection
    );
}

#[test]
fn upgraded_stores_resume_the_index_build_and_append_v09_bytes() {
    let temp = tempfile::tempdir().unwrap();
    let root = restore(temp.path());
    workload::advance(&root, false);
    workload::check(&root, true);
    assert_eq!(log_digest(&root.join("ordinary")), ADVANCED_ORDINARY);
    assert_eq!(log_digest(&root.join("economy")), ADVANCED_ECONOMY);
}

#[test]
fn upgraded_economy_store_survives_reclaim() {
    let temp = tempfile::tempdir().unwrap();
    let root = restore(temp.path());
    workload::advance(&root, true);
    workload::check(&root, true);
}

/// Only an intentional format or layout change should fail here. Show that
/// v0.9.0 reads the new bytes, or document the break, before replacing this.
#[test]
fn the_same_workload_writes_the_bytes_v09_wrote() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().canonicalize().unwrap();
    workload::write(&root);
    assert_unchanged(&root.join("ordinary"), ORDINARY);
    let economy = root.join("economy");
    assert_unchanged(&economy, ECONOMY);

    // File names carry a nonce. Compare their contents and every other field.
    let mut written = Vec::new();
    let selection = fs::read(economy.join("checkpoint.selection")).unwrap();
    let actual = selection_paths::rebase(&selection, |path| {
        written.push(fs::read(path).unwrap());
        PathBuf::from(format!("/{}", written.len()))
    });
    let mut count = 0;
    let expected = selection_paths::rebase(SELECTION, |_| {
        count += 1;
        PathBuf::from(format!("/{count}"))
    });
    assert!(written == [BASE, RUN], "base or run bytes changed");
    assert_eq!(actual, expected);
}

#[test]
fn damaged_released_files_are_refused() {
    for name in ["ordinary/records.log", "economy/records.log"] {
        let temp = tempfile::tempdir().unwrap();
        let root = restore(temp.path());
        let mut bytes = fs::read(root.join(name)).unwrap();
        let middle = bytes.len() / 2;
        bytes[middle] ^= 1;
        fs::write(root.join(name), &bytes).unwrap();
        let error = if name.starts_with("ordinary") {
            Store::open(root.join("ordinary")).err()
        } else {
            CheckpointStore::open_managed_with_deltas(root.join("economy")).err()
        };
        assert_eq!(
            error.expect(name).kind(),
            std::io::ErrorKind::InvalidData,
            "{name}"
        );
        assert!(fs::read(root.join(name)).unwrap() == bytes);
    }
}

#[cfg(feature = "encrypted-backup")]
#[test]
fn native_encrypted_store_opens_only_with_its_key_and_stays_writable() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("native");
    install(&path, NATIVE);
    let key: [u8; 32] = std::array::from_fn(|index| index as u8);
    let open = |key| Store::open_encrypted_with_limits(&path, key, Default::default());
    assert_eq!(
        open(&[255; 32]).err().unwrap().kind(),
        std::io::ErrorKind::InvalidData
    );
    assert!(Store::open(&path).is_err());
    assert_unchanged(&path, NATIVE);

    let store = open(&key).unwrap();
    workload::check_ordinary(&store, false);
    assert_unchanged(&path, NATIVE);
    workload::advance_ordinary(&store);
    drop(store);
    workload::check_ordinary(&open(&key).unwrap(), true);
    assert!(
        fs::read(path.join("records.log"))
            .unwrap()
            .starts_with(NATIVE[0])
    );
}

#[test]
fn released_bytes_match_the_archived_digests() {
    let files: [(&str, &[u8]); 9] = [
        ("base.bin", BASE),
        ("economy.log", ECONOMY[0]),
        ("economy.state", ECONOMY[1]),
        ("native.log", NATIVE[0]),
        ("native.state", NATIVE[1]),
        ("ordinary.log", ORDINARY[0]),
        ("ordinary.state", ORDINARY[1]),
        ("run.bin", RUN),
        ("selection.bin", SELECTION),
    ];
    let sums: String = files
        .iter()
        .map(|(name, bytes)| format!("{:x}  {name}\n", Sha256::digest(bytes)))
        .collect();
    assert_eq!(sums, include_str!("fixtures/mixed-v09/SHA256SUMS"));
}
