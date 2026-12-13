//! Creates, checks or advances the V3 fixture with the revision it is built
//! in. See README.md. Linux only, on a filesystem with user xattrs.
//!
//! Paths in an economy selection are absolute, so keep DIR at one location
//! when a second revision opens it.
#[path = "../tests/fixtures/selection_paths.rs"]
mod selection_paths;
#[path = "../tests/fixtures/mixed-v3/stores.rs"]
mod stores;
#[allow(dead_code)]
#[path = "../tests/fixtures/mixed-v09/workload.rs"]
mod workload;

use database_engine::Store;
use std::fs;
use std::path::Path;

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let args: Vec<&str> = args.iter().map(String::as_str).collect();
    let root = |dir: &str| fs::canonicalize(dir).unwrap();
    match args[..] {
        ["write", dir, out] => write(&root(dir), Path::new(out)),
        ["capture", dir, out] => capture(&root(dir), Path::new(out)),
        ["check", dir] => stores::check(&root(dir), false),
        ["advance", dir] => stores::advance(&root(dir), false),
        ["advance-reclaim", dir] => stores::advance(&root(dir), true),
        ["check-advanced", dir] => stores::check(&root(dir), true),
        _ => panic!("write DIR OUT | capture DIR OUT | check, advance, ... DIR"),
    }
}

/// The engine creates the empty store. Its identity is the only random input
/// to the logs, base and run, so the test can repeat them from `empty.log`.
fn write(root: &Path, out: &Path) {
    let empty = root.join("empty");
    drop(Store::open(&empty).unwrap());
    let log = fs::read(empty.join("records.log")).unwrap();
    assert!(log.starts_with(b"EMDALOG3"), "no user xattr support");
    let state = fs::read(empty.join("commit.state")).unwrap();
    assert_eq!(stores::witness(&empty), state);
    for name in ["ordinary", "economy"] {
        stores::install(&root.join(name), [&log, &state, &state]);
    }
    stores::fill(root);
    fs::write(out.join("empty.log"), log).unwrap();
    fs::write(out.join("commit.state"), state).unwrap();
    capture(root, out);
}

/// Copies logs and boundaries, and the files the selection names.
fn capture(root: &Path, out: &Path) {
    for name in ["ordinary", "economy"] {
        let store = root.join(name);
        fs::copy(store.join("records.log"), out.join(format!("{name}.log"))).unwrap();
        fs::write(out.join(format!("{name}.witness")), stores::witness(&store)).unwrap();
    }
    let selection = fs::read(root.join("economy/checkpoint.selection")).unwrap();
    let mut names = ["base.bin", "run.bin", "run-2.bin"].into_iter();
    selection_paths::rebase(&selection, |path| {
        fs::copy(path, out.join(names.next().unwrap())).unwrap();
        path.to_owned()
    });
    fs::write(out.join("selection.bin"), selection).unwrap();
}
