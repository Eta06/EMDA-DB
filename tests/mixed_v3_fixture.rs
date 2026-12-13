//! V3 stores with documents, SQL and KV written by v0.9.0 on Linux. See
//! fixtures/mixed-v3. The commit boundary lives in an xattr of the log.
use sha2::{Digest, Sha256};

const STATE: &[u8] = include_bytes!("fixtures/mixed-v3/commit.state");
// A new store's first boundary has the same bytes as its identity anchor.
const EMPTY: [&[u8]; 3] = [include_bytes!("fixtures/mixed-v3/empty.log"), STATE, STATE];
const ORDINARY: [&[u8]; 3] = [
    include_bytes!("fixtures/mixed-v3/ordinary.log"),
    STATE,
    include_bytes!("fixtures/mixed-v3/ordinary.witness"),
];
const ECONOMY: [&[u8]; 3] = [
    include_bytes!("fixtures/mixed-v3/economy.log"),
    STATE,
    include_bytes!("fixtures/mixed-v3/economy.witness"),
];
const BASE: &[u8] = include_bytes!("fixtures/mixed-v3/base.bin");
const RUN: &[u8] = include_bytes!("fixtures/mixed-v3/run.bin");
const SELECTION: &[u8] = include_bytes!("fixtures/mixed-v3/selection.bin");

#[test]
fn released_bytes_are_v3_and_match_the_archived_digests() {
    let files = [
        ("base.bin", BASE),
        ("commit.state", STATE),
        ("economy.log", ECONOMY[0]),
        ("economy.witness", ECONOMY[2]),
        ("empty.log", EMPTY[0]),
        ("ordinary.log", ORDINARY[0]),
        ("ordinary.witness", ORDINARY[2]),
        ("run.bin", RUN),
        ("selection.bin", SELECTION),
    ];
    let sums: String = files
        .iter()
        .map(|(name, bytes)| format!("{:x}  {name}\n", Sha256::digest(bytes)))
        .collect();
    assert_eq!(sums, include_str!("fixtures/mixed-v3/SHA256SUMS"));
    for [log, _, witness] in [EMPTY, ORDINARY, ECONOMY] {
        assert!(log.starts_with(b"EMDALOG3"));
        let boundary = u64::from_le_bytes(witness[24..32].try_into().unwrap());
        assert_eq!(boundary, log.len() as u64);
    }
}

#[cfg(target_os = "linux")]
#[path = "fixtures/selection_paths.rs"]
mod selection_paths;
#[cfg(target_os = "linux")]
#[path = "fixtures/mixed-v3/stores.rs"]
mod stores;
#[cfg(target_os = "linux")]
#[allow(dead_code)]
#[path = "fixtures/mixed-v09/workload.rs"]
mod workload;

#[cfg(target_os = "linux")]
mod linux {
    use super::*;
    use database_engine::{CheckpointStore, Store};
    use rustix::fs::{XattrFlags, removexattr, setxattr};
    use std::fs;
    use std::path::{Path, PathBuf};

    // Log, then boundary, after v0.9.0 ran `stores::advance` on its own files.
    const ADVANCED: [(&str, [&str; 2]); 2] = [
        (
            "ordinary",
            [
                "eb64b0f3cc0c5336988d477a887575a159c7ae8027a9d019e18c97734b61d8e4",
                "296801823a064e862d5c909c2f5d172b21cef31bf88a20ab4882d73859384c41",
            ],
        ),
        (
            "economy",
            [
                "f83e24a7d965e64d2ed89dbe149aba3136f100f79f6f621d37df6fb0227d777e",
                "6b46ec8c6f8c709af74a6c38f48fe707a1bfd2a767f75108585ffa0be6d8667e",
            ],
        ),
    ];

    fn restore(root: &Path) -> PathBuf {
        let root = root.canonicalize().unwrap();
        stores::install(&root.join("ordinary"), ORDINARY);
        let economy = root.join("economy");
        stores::install(&economy, ECONOMY);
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

    fn assert_unchanged(store: &Path, [log, state, witness]: [&[u8]; 3]) {
        assert!(fs::read(store.join("records.log")).unwrap() == log);
        assert_eq!(fs::read(store.join("commit.state")).unwrap(), state);
        assert_eq!(stores::witness(store), witness);
    }

    #[test]
    fn reads_and_rejected_edits_leave_released_files_unchanged() {
        let temp = tempfile::tempdir().unwrap();
        let root = restore(temp.path());
        let selection = fs::read(root.join("economy/checkpoint.selection")).unwrap();
        stores::check(&root, false);
        assert_unchanged(&root.join("ordinary"), ORDINARY);
        assert_unchanged(&root.join("economy"), ECONOMY);
        assert_eq!(
            fs::read(root.join("economy/checkpoint.selection")).unwrap(),
            selection
        );
    }

    #[test]
    fn later_writes_append_the_bytes_and_boundary_v09_wrote() {
        let temp = tempfile::tempdir().unwrap();
        let root = restore(temp.path());
        stores::advance(&root, false);
        stores::check(&root, true);
        for (name, expected) in ADVANCED {
            let store = root.join(name);
            let log = fs::read(store.join("records.log")).unwrap();
            let actual = [log, stores::witness(&store)].map(|b| format!("{:x}", Sha256::digest(b)));
            assert_eq!(actual, expected, "{name}");
            assert_eq!(fs::read(store.join("commit.state")).unwrap(), STATE);
        }
    }

    #[test]
    fn economy_reclaim_keeps_a_v3_log_and_every_value() {
        let temp = tempfile::tempdir().unwrap();
        let root = restore(temp.path());
        stores::advance(&root, true);
        stores::check(&root, true);
        let economy = root.join("economy");
        let log = fs::read(economy.join("records.log")).unwrap();
        assert!(log.starts_with(b"EMDALOG3"));
        assert_ne!(log[8..24], ECONOMY[0][8..24]);
        assert_eq!(stores::witness(&economy)[8..24], log[8..24]);
    }

    /// Only an intentional format or layout change should fail here. Show that
    /// v0.9.0 reads the new bytes, or document the break, before replacing it.
    #[test]
    fn the_same_workload_writes_the_bytes_v09_wrote() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().canonicalize().unwrap();
        for name in ["ordinary", "economy"] {
            stores::install(&root.join(name), EMPTY);
        }
        stores::fill(&root);
        assert_unchanged(&root.join("ordinary"), ORDINARY);
        assert_unchanged(&root.join("economy"), ECONOMY);

        // File names carry a nonce. Compare their contents and other fields.
        let mut written = Vec::new();
        let selection = fs::read(root.join("economy/checkpoint.selection")).unwrap();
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
    fn missing_or_damaged_boundaries_and_lost_records_are_refused() {
        for name in ["ordinary", "economy"] {
            for damage in ["missing", "corrupt", "truncated"] {
                let temp = tempfile::tempdir().unwrap();
                let store = restore(temp.path()).join(name);
                let path = store.join("records.log");
                let mut log = fs::read(&path).unwrap();
                let mut witness = stores::witness(&store);
                match damage {
                    // What a copy that drops xattrs leaves behind.
                    "missing" => removexattr(&path, stores::XATTR).unwrap(),
                    "corrupt" => {
                        witness[24] ^= 1;
                        setxattr(&path, stores::XATTR, &witness, XattrFlags::REPLACE).unwrap();
                    }
                    _ => {
                        // Write in place, since a new file would lose the xattr.
                        log.pop();
                        let file = fs::OpenOptions::new().write(true).open(&path).unwrap();
                        file.set_len(log.len() as u64).unwrap();
                    }
                }
                let error = if name == "ordinary" {
                    Store::open(&store).err()
                } else {
                    CheckpointStore::open_managed_with_deltas(&store).err()
                };
                assert_eq!(
                    error.expect(damage).kind(),
                    std::io::ErrorKind::InvalidData,
                    "{name} {damage}"
                );
                assert!(fs::read(&path).unwrap() == log, "{name} {damage}");
                if damage == "missing" {
                    assert!(removexattr(&path, stores::XATTR).is_err());
                } else {
                    assert_eq!(stores::witness(&store), witness);
                }
            }
        }
    }
}
