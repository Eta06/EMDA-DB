//! Writes the archive fixture with the revision it is built in. See README.md.
//! OUT must not exist. Uses only APIs present in v0.9.0.
use database_engine::{
    CollectionSchema, DocumentDatabase, SqlDatabase, Store, backup_encrypted_project,
    capture_encrypted_project_checkpoint, restore_encrypted_project, restore_encrypted_project_at,
};
use serde_json::json;
use sha2::{Digest, Sha256};
use std::fs;
use std::path::Path;

fn key(first: u8) -> [u8; 32] {
    std::array::from_fn(|index| first + index as u8)
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

/// SHA-256 over every live entry, internal keys included.
fn contents(store: &Store) -> String {
    let mut digest = Sha256::new();
    let mut after: Option<Vec<u8>> = None;
    loop {
        let page = store.scan(after.as_deref(), None, 1024).unwrap();
        let Some((last, _)) = page.last() else { break };
        after = Some(last.clone());
        for (key, value) in &page {
            for part in [key, value] {
                digest.update((part.len() as u64).to_le_bytes());
                digest.update(part);
            }
        }
    }
    hex(&digest.finalize())
}

fn blob() -> Vec<u8> {
    (0..70_000_u32).map(|n| (n % 251) as u8).collect()
}

fn seed(store: &Store) {
    store.put(b"alpha", b"first").unwrap();
    store.put(&[0, 255], &[0, 255, 1, 254, 0, 128]).unwrap();
    store.put(b"blob", &blob()).unwrap();
    store.put(b"doomed", b"present").unwrap();
    store.put(b"empty", b"").unwrap();
}

fn revise(store: &Store) {
    store.put(b"alpha", b"second").unwrap();
    store.delete(b"doomed").unwrap();
    store.put(b"later", b"after the checkpoint").unwrap();
}

fn new_v2(path: &Path) -> Store {
    fs::create_dir(path).unwrap();
    fs::write(
        path.join("records.log"),
        include_bytes!("../tests/fixtures/v2-empty-records.log"),
    )
    .unwrap();
    fs::write(
        path.join("commit.state"),
        include_bytes!("../tests/fixtures/v2-empty-commit.state"),
    )
    .unwrap();
    Store::open(path).unwrap()
}

fn project(work: &Path, out: &Path) {
    let archive_key = key(0);
    let source = work.join("project");
    fs::create_dir(&source).unwrap();
    let data = new_v2(&source.join("data"));
    let sql = new_v2(&source.join("sql"));
    {
        seed(&data);
        let docs = DocumentDatabase::new(&data);
        docs.create_collection("notes", CollectionSchema::default())
            .unwrap();
        docs.insert("notes", "one", &json!({"text": "é🐈", "n": u64::MAX}))
            .unwrap();
        let tables = SqlDatabase::new(DocumentDatabase::new(&sql));
        for statement in [
            "CREATE TABLE item (id INTEGER PRIMARY KEY, label TEXT)",
            "INSERT INTO item VALUES (1, 'kept'), (2, 'edited'), (3, 'removed')",
        ] {
            tables.execute(statement, &[]).unwrap();
        }
    }
    let early = [contents(&data), contents(&sql)];
    let manifest =
        capture_encrypted_project_checkpoint(&data, &sql, &archive_key, 1 << 30).unwrap();
    fs::create_dir(out.join("checkpoint")).unwrap();
    fs::write(out.join("checkpoint/manifest"), manifest).unwrap();
    {
        revise(&data);
        let docs = DocumentDatabase::new(&data);
        docs.insert("notes", "two", &json!({"text": "later"}))
            .unwrap();
        let tables = SqlDatabase::new(DocumentDatabase::new(&sql));
        for statement in [
            "UPDATE item SET label = 'changed' WHERE id = 2",
            "DELETE FROM item WHERE id = 3",
            "INSERT INTO item VALUES (4, 'added')",
        ] {
            tables.execute(statement, &[]).unwrap();
        }
    }
    let late = [contents(&data), contents(&sql)];
    drop((data, sql));
    backup_encrypted_project(
        &source,
        out.join("project"),
        &archive_key,
        None,
        Default::default(),
    )
    .unwrap();

    // The releasing version must recover both states from its own output.
    let store_key = key(96);
    for (name, expected, at) in [("late", &late, false), ("early", &early, true)] {
        let restored = work.join(name);
        if at {
            restore_encrypted_project_at(
                out.join("project"),
                out.join("checkpoint"),
                &restored,
                &archive_key,
                &store_key,
                Default::default(),
            )
            .unwrap();
        } else {
            restore_encrypted_project(
                out.join("project"),
                &restored,
                &archive_key,
                &store_key,
                Default::default(),
            )
            .unwrap();
        }
        for (member, expected) in ["data", "sql"].into_iter().zip(expected) {
            let store = Store::open_encrypted_with_limits(
                restored.join(member),
                &store_key,
                Default::default(),
            )
            .unwrap();
            assert_eq!(&contents(&store), expected);
            println!("{name} {member} contents {expected}");
        }
    }
    let offsets =
        database_engine::encrypted_project_checkpoint_offsets(out.join("checkpoint"), &archive_key)
            .unwrap();
    println!("checkpoint offsets {offsets:?}");
}

fn single(work: &Path, out: &Path, native: bool) {
    let name = if native { "native" } else { "ordinary" };
    let checkpoint_key = key(32);
    let live_key = key(64);
    let source = work.join(name);
    let store = if native {
        Store::open_encrypted_with_limits(&source, &live_key, Default::default()).unwrap()
    } else {
        new_v2(&source)
    };
    let target = out.join(name);
    fs::create_dir(&target).unwrap();
    seed(&store);
    let digest = store
        .checkpoint_encrypted_detailed(target.join("checkpoint.emda"), &checkpoint_key)
        .unwrap();
    revise(&store);
    let expected = contents(&store);
    drop(store);
    for file in ["records.log", "commit.state"] {
        fs::copy(source.join(file), target.join(file)).unwrap();
    }
    let reopened = Store::open_with_encrypted_checkpoint(
        &source,
        target.join("checkpoint.emda"),
        &digest,
        &checkpoint_key,
        native.then_some(&live_key),
    )
    .unwrap();
    assert_eq!(contents(&reopened), expected);
    println!("{name} checkpoint digest {}", hex(&digest));
    println!("{name} contents {expected}");
}

fn main() {
    let out = std::env::args_os()
        .nth(1)
        .expect("usage: archive_fixture <new-directory>");
    let out = Path::new(&out);
    fs::create_dir(out).unwrap();
    let work = tempfile::tempdir().unwrap();
    let work = work.path().canonicalize().unwrap();
    project(&work, out);
    single(&work, out, false);
    single(&work, out, true);
}
