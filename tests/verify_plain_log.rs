#![cfg(feature = "server")]

use sha2::{Digest, Sha256};
use std::fs;
use std::os::unix::fs::{PermissionsExt, symlink};
use std::path::Path;
use std::process::{Command, Output};

fn fixture(name: &str) -> tempfile::TempDir {
    let dir = tempfile::tempdir().unwrap();
    fs::set_permissions(dir.path(), fs::Permissions::from_mode(0o700)).unwrap();
    fs::write(dir.path().join("store.lock"), []).unwrap();
    for file in ["records.log", "commit.state"] {
        fs::copy(
            format!("tests/fixtures/{name}-{file}"),
            dir.path().join(file),
        )
        .unwrap();
    }
    dir
}

fn run(path: &Path, args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_emda-server"))
        .arg("verify-plain-log")
        .arg(path)
        .args(args)
        .output()
        .unwrap()
}

fn refuse(path: &Path, args: &[&str]) {
    let out = run(path, args);
    assert_eq!(out.status.code(), Some(1));
    assert!(out.stdout.is_empty());
    assert!(!out.stderr.is_empty());
}

fn check(path: &Path, count: usize) {
    let log = fs::read(path.join("records.log")).unwrap();
    let sha = format!("{:x}", Sha256::digest(&log));
    let len = log.len().to_string();
    for args in [vec![len.as_str()], vec![len.as_str(), sha.as_str()]] {
        let out = run(path, &args);
        assert!(
            out.status.success(),
            "{:?}",
            String::from_utf8_lossy(&out.stderr)
        );
        assert_eq!(
            serde_json::from_slice::<serde_json::Value>(&out.stdout).unwrap(),
            serde_json::json!({"log_bytes":log.len(),"sha256":sha,"operations":count,"expected_sha256_checked":args.len()==2})
        );
    }
    refuse(path, &[&(log.len() - 1).to_string()]);
    refuse(path, &[&len, &"0".repeat(64)]);
    refuse(path, &[&len, "bad"]);
    assert_eq!(log, fs::read(path.join("records.log")).unwrap());
}

#[test]
fn v2_digest_limits_and_batch_count() {
    check(fixture("v2-empty").path(), 0);
    check(fixture("v2-batch").path(), 2);
}

#[cfg(target_os = "linux")]
#[test]
fn v3_requires_matching_metadata() {
    use rustix::fs::{XattrFlags, setxattr};
    let dir = fixture("v3-mixed");
    refuse(dir.path(), &["1000"]);
    setxattr(
        dir.path().join("records.log"),
        "user.db.commit.v3",
        include_bytes!("fixtures/v3-mixed-metadata.state"),
        XattrFlags::empty(),
    )
    .unwrap();
    check(dir.path(), 6);
}

#[test]
fn corruption_and_unwitnessed_tail_are_never_repaired() {
    let dir = fixture("v2-batch");
    for name in ["records.log", "commit.state"] {
        let path = dir.path().join(name);
        let original = fs::read(&path).unwrap();
        let mut flipped = original.clone();
        *flipped.last_mut().unwrap() ^= 1;
        for damaged in [
            flipped,
            original[..original.len() - 1].to_vec(),
            [original.as_slice(), b"x"].concat(),
        ] {
            fs::write(&path, &damaged).unwrap();
            refuse(dir.path(), &["1000"]);
            assert_eq!(fs::read(&path).unwrap(), damaged);
        }
        fs::write(path, original).unwrap();
    }
}

#[test]
fn superseded_payload_still_checked_while_offline() {
    let dir = tempfile::tempdir().unwrap();
    fs::set_permissions(dir.path(), fs::Permissions::from_mode(0o700)).unwrap();
    let store = database_engine::Store::open(dir.path()).unwrap();
    store.put(b"k", b"historical").unwrap();
    store.put(b"k", b"current").unwrap();
    refuse(dir.path(), &["1000"]);
    drop(store);
    check(dir.path(), 2);
    let path = dir.path().join("records.log");
    let mut log = fs::read(&path).unwrap();
    let at = log.windows(10).position(|v| v == b"historical").unwrap();
    log[at] ^= 1;
    fs::write(path, &log).unwrap();
    refuse(
        dir.path(),
        &["1000", &format!("{:x}", Sha256::digest(&log))],
    );
}

#[test]
fn rejects_linked_inputs_and_missing_lock() {
    for name in ["records.log", "commit.state", "store.lock"] {
        let dir = fixture("v2-batch");
        let path = dir.path().join(name);
        let other = dir.path().join("other");
        fs::rename(&path, &other).unwrap();
        refuse(dir.path(), &["1000"]);
        assert!(!path.exists());
        symlink(&other, &path).unwrap();
        refuse(dir.path(), &["1000"]);
        fs::remove_file(&path).unwrap();
        fs::hard_link(other, path).unwrap();
        refuse(dir.path(), &["1000"]);
    }
}

#[test]
fn correct_outer_crc_does_not_hide_a_damaged_batch_child() {
    let dir = fixture("v2-batch");
    let path = dir.path().join("records.log");
    let mut bytes = fs::read(&path).unwrap();
    let end = bytes.len() - 4;
    assert_eq!(&bytes[28..32], b"DB02");
    assert_eq!(&bytes[72..75], b"one");
    bytes[72] ^= 1;
    let outer = crc32fast::hash(&bytes[28..end]);
    bytes[end..].copy_from_slice(&outer.to_le_bytes());
    fs::write(path, &bytes).unwrap();
    refuse(
        dir.path(),
        &["1000", &format!("{:x}", Sha256::digest(&bytes))],
    );
}

#[path = "fixtures/selection_paths.rs"]
mod selection_paths;

#[test]
fn v09_fold_digest_covers_corruption_but_physical_check_rejects_it() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().canonicalize().unwrap();
    fs::set_permissions(&path, fs::Permissions::from_mode(0o700)).unwrap();
    let source = Path::new("tests/fixtures/fold-damage-v09");
    for line in include_str!("fixtures/fold-damage-v09/SHA256SUMS").lines() {
        let (expected, name) = line.split_once("  ").unwrap();
        let data = fs::read(source.join(name)).unwrap();
        assert_eq!(format!("{:x}", Sha256::digest(&data)), expected);
    }
    let mut bytes = fs::read(source.join("records.log")).unwrap();
    let base = fs::read(source.join("base.bin")).unwrap();
    assert_eq!(&base[..8], b"EMDAIDX1");
    assert_eq!(&base[8..16], &(bytes.len() as u64).to_le_bytes());
    assert_eq!(&base[36..68], &Sha256::digest(&bytes)[..]);
    let selected = fs::read(source.join("checkpoint.selection")).unwrap();
    let moved = selection_paths::rebase(&selected, |old| {
        let target = path.join(old.file_name().unwrap());
        fs::write(&target, &base).unwrap();
        target
    });
    fs::write(path.join("checkpoint.selection"), &moved).unwrap();
    fs::write(path.join("store.lock"), []).unwrap();
    fs::copy(source.join("commit.state"), path.join("commit.state")).unwrap();
    fs::write(path.join("records.log"), &bytes).unwrap();
    let out = run(&path, &["124", &format!("{:x}", Sha256::digest(&bytes))]);
    assert_eq!(out.status.code(), Some(1));
    assert!(out.stdout.is_empty());
    assert!(String::from_utf8_lossy(&out.stderr).contains("record checksum mismatch"));
    assert_eq!(fs::read(path.join("records.log")).unwrap(), bytes);
    assert_eq!(fs::read(path.join("checkpoint.selection")).unwrap(), moved);

    // Control on synthetic bytes only. The old checkpoint now disagrees
    // with the log, but the record scanner must be independent of it.
    assert_eq!(&bytes[48..58], b"iistorical");
    bytes[48] ^= 1;
    fs::write(path.join("records.log"), bytes).unwrap();
    check(&path, 3);
}
