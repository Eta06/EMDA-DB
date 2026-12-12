//! Cross-version recovery from frozen v0.8.0 bytes. See fixtures/economy-v08.
use database_engine::CheckpointStore;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs;
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};

const V1: &[u8] = include_bytes!("fixtures/economy-v08/selection-v1.bin");
const V2: &[u8] = include_bytes!("fixtures/economy-v08/selection-v2.bin");
const BASE: &[u8] = include_bytes!("fixtures/economy-v08/base.bin");
const RUN: &[u8] = include_bytes!("fixtures/economy-v08/run.bin");
const LOG: &[u8] = include_bytes!("fixtures/economy-v08/records.log");
const STATE: &[u8] = include_bytes!("fixtures/economy-v08/commit.state");

// The two manifests contain absolute paths. Check the source checksum first,
// then change only each parent directory, its path length and the checksum.
// Don't use the current engine's selection encoder to build test inputs.
fn relocate(root: &Path, selection: &[u8]) -> PathBuf {
    let path = root.canonicalize().unwrap().join("data");
    fs::create_dir(&path).unwrap();
    fs::write(path.join("store.lock"), []).unwrap();
    fs::write(path.join("records.log"), LOG).unwrap();
    fs::write(path.join("commit.state"), STATE).unwrap();
    let (payload, hash) = selection.split_at(selection.len() - 32);
    assert_eq!(&Sha256::digest(payload)[..], hash);
    let mut output = payload[..8].to_vec();
    let mut rest = &payload[8..];
    let mut install = |bytes: &[u8], metadata: usize| {
        let size = u32::from_le_bytes(rest[..4].try_into().unwrap()) as usize;
        let old = Path::new(std::ffi::OsStr::from_bytes(&rest[4..4 + size]));
        let target = path.join(old.file_name().unwrap());
        fs::write(&target, bytes).unwrap();
        let name = target.as_os_str().as_bytes();
        output.extend_from_slice(&(name.len() as u32).to_le_bytes());
        output.extend_from_slice(name);
        let end = 4 + size + metadata;
        output.extend_from_slice(&rest[4 + size..end]);
        rest = &rest[end..];
    };
    match &payload[..8] {
        b"EMDASEL1" => install(BASE, 32),
        b"EMDASEL2" => {
            install(BASE, 32 + 16 + 4);
            install(RUN, 32 + 4 * 8);
        }
        _ => panic!("unknown fixture"),
    }
    assert!(rest.is_empty());
    output.extend_from_slice(&Sha256::digest(&output));
    fs::write(path.join("checkpoint.selection"), output).unwrap();
    path
}

type Model = BTreeMap<Vec<u8>, Vec<u8>>;

fn check(store: &CheckpointStore, expected: &Model) {
    let rows: Vec<_> = expected.clone().into_iter().collect();
    assert_eq!(store.scan(None, None, 100).unwrap(), rows);
    let keys: Vec<_> = expected.keys().cloned().collect();
    assert_eq!(store.scan_keys(b"", None, 100).unwrap(), keys);
    for (key, value) in expected {
        assert_eq!(store.get(key).unwrap().as_ref(), Some(value));
    }
    assert_eq!(store.get(b"deleted").unwrap(), None);
}

#[test]
fn both_selections_replay_the_same_log_and_accept_new_writes() {
    for selection in [V1, V2] {
        let dir = tempfile::tempdir().unwrap();
        let path = relocate(dir.path(), selection);
        let mut model = Model::from([
            (vec![0, 255], vec![254, 1]),
            (b"base".to_vec(), b"third".to_vec()),
            (b"empty".to_vec(), vec![]),
            (b"inline".to_vec(), vec![0xab; 64]),
            (b"large".to_vec(), vec![0xcd; 65]),
            (b"shadow".to_vec(), b"overlay".to_vec()),
            (b"suffix".to_vec(), b"tail".to_vec()),
        ]);
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        check(&store, &model);
        assert_eq!(fs::read(path.join("records.log")).unwrap(), LOG);
        assert_eq!(fs::read(path.join("commit.state")).unwrap(), STATE);
        store.set_delta_quota(Some(16 << 20)).unwrap();
        store.set_delta_reclaim_reserve(true).unwrap();
        store.set_delta_reclaim_reserve_options(true, true).unwrap();
        store.put(b"inline", &[10; 65]).unwrap();
        model.insert(b"inline".to_vec(), vec![10; 65]);
        store.delete(b"shadow").unwrap();
        model.remove(b"shadow".as_slice());
        store.publish_delta().unwrap();
        check(&store, &model);
        let (store, _) = store
            .reclaim_delta(&path.with_file_name("data.reclaim"), 0)
            .map_err(|(_, error)| error)
            .unwrap();
        check(&store, &model);
        store.put(b"after", b"reclaim").unwrap();
        model.insert(b"after".to_vec(), b"reclaim".to_vec());
        drop(store);
        check(
            &CheckpointStore::open_managed_with_deltas(&path).unwrap(),
            &model,
        );
    }
}

#[test]
fn damaged_historical_inputs_never_fall_back_to_a_shorter_view() {
    for suffix in [
        "emda-base",
        "emda-run",
        "checkpoint.selection",
        "records.log",
    ] {
        let dir = tempfile::tempdir().unwrap();
        let path = relocate(dir.path(), V2);
        let target = fs::read_dir(&path)
            .unwrap()
            .map(|e| e.unwrap().path())
            .find(|p| p.file_name().unwrap().to_str().unwrap().ends_with(suffix))
            .unwrap();
        let mut bytes = fs::read(&target).unwrap();
        let middle = bytes.len() / 2;
        bytes[middle] ^= 1;
        fs::write(&target, &bytes).unwrap();
        let error = CheckpointStore::open_managed_with_deltas(&path)
            .err()
            .expect(suffix);
        assert_eq!(
            error.kind(),
            std::io::ErrorKind::InvalidData,
            "{suffix}: {error}"
        );
        assert_eq!(fs::read(target).unwrap(), bytes);
        assert_eq!(fs::read(path.join("commit.state")).unwrap(), STATE);
    }
}

#[test]
fn released_bytes_match_the_archived_digests() {
    use std::fmt::Write;
    let mut sums = String::new();
    for (file, bytes) in [
        ("base.bin", BASE),
        ("run.bin", RUN),
        ("records.log", LOG),
        ("commit.state", STATE),
        ("selection-v1.bin", V1),
        ("selection-v2.bin", V2),
    ] {
        writeln!(&mut sums, "{:x}  {file}", Sha256::digest(bytes)).unwrap();
    }
    assert_eq!(sums, include_str!("fixtures/economy-v08/SHA256SUMS"));
}
