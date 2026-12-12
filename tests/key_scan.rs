//! `scan_keys` on both engines: ordered prefix pages match a model across the
//! base checkpoint, delta runs and overlay, never read log values, read only
//! the index blocks a page needs and fail closed on damaged ones.
use database_engine::{BatchOperation, CheckpointStore, Store};
use std::collections::BTreeSet;
use std::io::{self, ErrorKind};
use std::os::unix::fs::FileExt;
use std::path::{Path, PathBuf};

type Model = BTreeSet<Vec<u8>>;
type Pages<'a> = dyn Fn(&[u8], Option<&[u8]>, usize) -> io::Result<Vec<Vec<u8>>> + 'a;

// Large enough never to be stored inline in a checkpoint block, so a damaged
// log proves that values were not read.
const VALUE: [u8; 2048] = [7; 2048];

fn prefixes() -> Vec<Vec<u8>> {
    let mut prefixes: Vec<Vec<u8>> = [
        &b""[..],
        b"\0",
        b"\0\0",
        b"a",
        b"a\0",
        b"a\xff",
        b"a\xff\xff",
        b"ab",
        b"b",
        b"missing",
        b"bulk-",
        b"bulk-00001",
        b"bulk-000010",
        b"\xfe",
        b"\xfe\xff",
        b"\xff",
        b"\xff\xff",
    ]
    .iter()
    .map(|p| p.to_vec())
    .collect();
    prefixes.push(vec![0xff; 1023]);
    prefixes.push(vec![0xff; 1024]);
    prefixes
}

fn edge_keys() -> Vec<Vec<u8>> {
    let mut keys = prefixes();
    keys.retain(|key| !key.is_empty() && key != b"missing");
    for key in [
        &b"\0\x01"[..],
        b"a\0\0",
        b"a\x01",
        b"a\xfe",
        b"a\xff\x00",
        b"a\xff\xff\xff",
        b"abc",
        b"b\0",
        b"\xfe\xff\xff",
        b"\xff\0",
        b"\xff\xfe",
        b"\xff\xff\0",
    ] {
        keys.push(key.to_vec());
    }
    let mut long = vec![b'a'; 1024];
    keys.push(long.clone());
    long[1023] = 0xff;
    keys.push(long);
    keys
}

fn bulk(n: u32) -> Vec<u8> {
    format!("bulk-{n:06}").into_bytes()
}

/// Every prefix, paged to exhaustion with several limits, plus cursors that
/// are not themselves stored keys.
fn check(scan: &Pages<'_>, model: &Model) {
    for prefix in prefixes() {
        let expected: Vec<_> = model
            .iter()
            .filter(|key| key.starts_with(&prefix))
            .cloned()
            .collect();
        for limit in [1, 2, 7, 256, 257] {
            // Single-key pages over the large bulk range add only time.
            if limit < 7 && expected.len() > 200 {
                continue;
            }
            let mut after: Option<Vec<u8>> = None;
            let mut found = Vec::new();
            loop {
                let page = scan(&prefix, after.as_deref(), limit).unwrap();
                assert!(page.len() <= limit);
                // A short page is final.
                let remaining = expected.len() - found.len();
                assert_eq!(page.len(), remaining.min(limit), "{prefix:?} {limit}");
                let Some(last) = page.last() else { break };
                after = Some(last.clone());
                found.extend(page);
            }
            assert!(found == expected, "prefix {prefix:?} limit {limit}");
        }
        // Cursors at, just above and far above the prefix.
        for suffix in [&b""[..], b"\0", b"1", b"\xff\xff"] {
            let cursor = [&prefix[..], suffix].concat();
            if cursor.is_empty() || cursor.len() > 1024 {
                continue;
            }
            let want: Vec<_> = expected
                .iter()
                .filter(|key| **key > cursor)
                .take(5)
                .cloned()
                .collect();
            assert_eq!(scan(&prefix, Some(&cursor), 5).unwrap(), want);
        }
    }
}

fn check_arguments(scan: &Pages<'_>) {
    let long = vec![b'a'; 1025];
    for (prefix, after, limit) in [
        (&b""[..], None, 0),
        (b"", None, 258),
        (b"", None, usize::MAX),
        (&long, None, 1),
        (b"", Some(&long[..]), 1),
        (b"", Some(&b""[..]), 1),
        (b"b", Some(&b"a"[..]), 1),
        (b"ab", Some(&b"a"[..]), 1),
        (b"a", Some(&b"b"[..]), 1),
    ] {
        let error = scan(prefix, after, limit).unwrap_err();
        assert_eq!(error.kind(), ErrorKind::InvalidInput, "{error}");
    }
}

fn put_all(write: impl Fn(&[BatchOperation<'_>]) -> io::Result<()>, keys: &[Vec<u8>]) {
    for chunk in keys.chunks(200) {
        let ops: Vec<_> = chunk
            .iter()
            .map(|key| BatchOperation::Put { key, value: &VALUE })
            .collect();
        write(&ops).unwrap();
    }
}

/// A managed store whose base checkpoint holds the edge and `count` bulk keys.
fn managed(root: &Path, count: u32) -> (PathBuf, Model) {
    let path = root.join("store");
    let store = Store::open(&path).unwrap();
    let mut keys = edge_keys();
    keys.extend((0..count).map(bulk));
    put_all(|ops| store.write_batch(ops), &keys);
    let digest = store.checkpoint_to(root.join("initial")).unwrap();
    drop(store);
    let checkpoint = CheckpointStore::open(&path, root.join("initial"), &digest).unwrap();
    checkpoint.rollover_managed(root.join("managed")).unwrap();
    drop(checkpoint);
    (path, keys.into_iter().collect())
}

/// Deletes, resurrects and adds keys, including prefix keys themselves.
fn mutate(store: &CheckpointStore, model: &mut Model, round: u32) {
    let edges = edge_keys();
    for (index, key) in edges.iter().enumerate() {
        match (index as u32 + round) % 3 {
            0 => {
                store.delete(key).unwrap();
                model.remove(key);
            }
            1 => {
                store.put(key, &VALUE).unwrap();
                model.insert(key.clone());
            }
            _ => {}
        }
    }
    // A long run of tombstones, then new keys between and beyond base keys.
    for n in 100 * round..100 * round + 300 {
        store.delete(&bulk(n)).unwrap();
        model.remove(&bulk(n));
    }
    let added: Vec<_> = (0..300)
        .map(|n| [&bulk(n * 5)[..], &[round as u8]].concat())
        .collect();
    put_all(|ops| store.write_batch(ops), &added);
    model.extend(added);
}

// Overwrite a file in place from `start`, keeping its length.
fn damage(path: &Path, start: u64) {
    let file = std::fs::OpenOptions::new().write(true).open(path).unwrap();
    let length = file.metadata().unwrap().len();
    file.write_all_at(&vec![0x5a; (length - start) as usize], start)
        .unwrap();
}

#[test]
fn memory_index_pages_match_the_model_and_skip_values() {
    let root = tempfile::tempdir().unwrap();
    let mut store = Store::open(root.path()).unwrap();
    check(&|p, a, l| store.scan_keys(p, a, l), &Model::new());
    check_arguments(&|p, a, l| store.scan_keys(p, a, l));

    let mut keys = edge_keys();
    keys.extend((0..600).map(bulk));
    put_all(|ops| store.write_batch(ops), &keys);
    let mut model: Model = keys.into_iter().collect();
    for key in edge_keys().iter().step_by(3) {
        store.delete(key).unwrap();
        model.remove(key);
    }
    check(&|p, a, l| store.scan_keys(p, a, l), &model);
    drop(store);
    store = Store::open(root.path()).unwrap();
    check(&|p, a, l| store.scan_keys(p, a, l), &model);

    store.enable_direct_read_limit(1).unwrap();
    store.scan_keys(b"", None, 1).unwrap();
    assert_eq!(store.direct_read_status().active, Some(0));
    store.set_active_direct_read_limit(0).unwrap();
    assert_eq!(
        store.scan_keys(b"", None, 1).unwrap_err().kind(),
        ErrorKind::WouldBlock
    );
    store.set_active_direct_read_limit(1).unwrap();

    damage(&root.path().join("records.log"), 64);
    assert_eq!(
        store.get(&bulk(1)).unwrap_err().kind(),
        ErrorKind::InvalidData
    );
    check(&|p, a, l| store.scan_keys(p, a, l), &model);
}

#[test]
fn checkpoint_pages_merge_base_runs_and_overlay() {
    let root = tempfile::tempdir().unwrap();
    let (path, mut model) = managed(root.path(), 1_500);
    {
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        check(&|p, a, l| store.scan_keys(p, a, l), &model);
        check_arguments(&|p, a, l| store.scan_keys(p, a, l));
        // Overlay over base only.
        mutate(&store, &mut model, 0);
        check(&|p, a, l| store.scan_keys(p, a, l), &model);
        // Runs over base, without and with a newer overlay.
        for round in 1..3 {
            store.publish_delta().unwrap();
            assert_eq!(store.delta_runs().unwrap(), round as usize);
            check(&|p, a, l| store.scan_keys(p, a, l), &model);
            mutate(&store, &mut model, round);
            check(&|p, a, l| store.scan_keys(p, a, l), &model);
        }
    }
    let mut store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    check(&|p, a, l| store.scan_keys(p, a, l), &model);

    store.enable_direct_read_limit(1).unwrap();
    store.scan_keys(b"", None, 1).unwrap();
    assert_eq!(store.direct_read_status().active, Some(0));
    store.set_active_direct_read_limit(0).unwrap();
    assert_eq!(
        store.scan_keys(b"", None, 1).unwrap_err().kind(),
        ErrorKind::WouldBlock
    );
    store.set_active_direct_read_limit(1).unwrap();

    damage(&path.join("records.log"), 64);
    assert_eq!(
        store.get(&bulk(1_200)).unwrap_err().kind(),
        ErrorKind::InvalidData
    );
    check(&|p, a, l| store.scan_keys(p, a, l), &model);
}

#[test]
fn checkpoint_pages_of_an_empty_store_are_empty() {
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("store");
    let checkpoint = root.path().join("checkpoint");
    let store = Store::open(&path).unwrap();
    let digest = store.checkpoint_to(&checkpoint).unwrap();
    drop(store);
    let store = CheckpointStore::open(&path, &checkpoint, &digest).unwrap();
    check(&|p, a, l| store.scan_keys(p, a, l), &Model::new());
}

#[test]
fn damaged_base_blocks_fail_only_the_pages_that_need_them() {
    let root = tempfile::tempdir().unwrap();
    // Enough keys for several 32 KiB index blocks.
    let (path, model) = managed(root.path(), 6_000);
    let store = CheckpointStore::open_managed(&path).unwrap();
    store.set_checkpoint_block_cache_limit(0).unwrap();
    let base = root.path().join("managed");
    let length = std::fs::metadata(&base).unwrap().len();
    damage(&base, length / 2);
    // Early pages still work: nothing scans the whole index.
    let early: Vec<_> = model
        .iter()
        .filter(|key| key.starts_with(b"a"))
        .cloned()
        .collect();
    assert_eq!(store.scan_keys(b"a", None, 257).unwrap(), early);
    // Pages that reach a damaged block return no partial result.
    for prefix in [&b"\xff"[..], b"bulk-0059"] {
        let error = store.scan_keys(prefix, None, 257).unwrap_err();
        assert_eq!(error.kind(), ErrorKind::InvalidData, "{error}");
    }
    let mut after: Option<Vec<u8>> = None;
    let error = loop {
        match store.scan_keys(b"", after.as_deref(), 100) {
            Ok(page) => after = Some(page.last().expect("damage was skipped").clone()),
            Err(error) => break error,
        }
    };
    assert_eq!(error.kind(), ErrorKind::InvalidData, "{error}");
}

#[test]
fn a_damaged_delta_block_fails_closed() {
    let root = tempfile::tempdir().unwrap();
    let (path, mut model) = managed(root.path(), 1_500);
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    mutate(&store, &mut model, 0);
    store.publish_delta().unwrap();
    let run = std::fs::read_dir(&path)
        .unwrap()
        .map(|entry| entry.unwrap().path())
        .find(|p| p.extension().is_some_and(|e| e == "emda-run"))
        .unwrap();
    // Damage every data block but keep the file's length.
    damage(&run, 104);
    for prefix in [&b""[..], b"bulk-"] {
        let error = store.scan_keys(prefix, None, 257).unwrap_err();
        assert_eq!(error.kind(), ErrorKind::InvalidData, "{error}");
    }
}
