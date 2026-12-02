//! Real ENOSPC during spill verification, on a small disposable filesystem.
//! Run only where `EMDA_ENOSPC_DIR` names an empty directory on such a
//! filesystem (for example a size-limited tmpfs in a container); it fills
//! that filesystem on purpose.
use database_engine::{BatchOperation, CheckpointStore, Store};
use std::io::Write;
use std::path::Path;

fn write_keys(store: &CheckpointStore, prefix: &str, count: u32) {
    for start in (0..count).step_by(500) {
        let keys: Vec<_> = (start..(start + 500).min(count))
            .map(|n| format!("{prefix}{n:06}").into_bytes())
            .collect();
        let ops: Vec<_> = keys
            .iter()
            .map(|key| BatchOperation::Put { key, value: key })
            .collect();
        store.write_batch(&ops).unwrap();
    }
}

fn stages(path: &Path) -> usize {
    std::fs::read_dir(path)
        .unwrap()
        .filter(|entry| {
            entry
                .as_ref()
                .unwrap()
                .file_name()
                .to_string_lossy()
                .starts_with(".emda-stage")
        })
        .count()
}

fn digest_files(path: &Path) -> Vec<(String, Vec<u8>)> {
    let mut files: Vec<_> = std::fs::read_dir(path)
        .unwrap()
        .map(|entry| entry.unwrap().path())
        .filter(|path| path.is_file())
        .map(|path| {
            (
                path.file_name().unwrap().to_string_lossy().into_owned(),
                std::fs::read(&path).unwrap(),
            )
        })
        .collect();
    files.sort();
    files
}

#[test]
#[ignore = "fills a disposable filesystem; set EMDA_ENOSPC_DIR"]
fn spill_scratch_enospc_fails_the_open_and_leaves_the_store_unchanged() {
    let Ok(root) = std::env::var("EMDA_ENOSPC_DIR") else {
        return;
    };
    let root = Path::new(&root);
    let path = root.join("store");
    {
        let store = Store::open(&path).unwrap();
        let digest = store.checkpoint_to(root.join("initial")).unwrap();
        drop(store);
        CheckpointStore::open(&path, root.join("initial"), &digest)
            .unwrap()
            .rollover_managed(root.join("managed"))
            .unwrap();
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        write_keys(&store, "a", 12_000);
        store.publish_delta().unwrap();
        write_keys(&store, "b", 12_000);
        store.publish_delta().unwrap();
        store.merge_deltas().unwrap();
        store.cleanup_delta_orphans().unwrap();
    }
    let before = digest_files(&path);
    // Fill the filesystem completely.
    let filler = root.join("filler");
    {
        let mut file = std::fs::File::create(&filler).unwrap();
        let chunk = vec![0x5a_u8; 64 * 1024];
        loop {
            match file.write(&chunk) {
                Ok(0) => break,
                Ok(_) => {}
                Err(error) => {
                    eprintln!("filled: {error}");
                    break;
                }
            }
        }
        let _ = file.sync_all();
    }
    let error = CheckpointStore::open_managed_with_deltas(&path)
        .err()
        .expect("the spill scratch must not fit");
    eprintln!(
        "open with a full filesystem: kind={:?} {error}",
        error.kind()
    );
    assert_eq!(stages(&path), 0, "scratch removed after ENOSPC");
    assert_eq!(digest_files(&path), before, "store files unchanged");
    // Leave room for the stage but not for a spill chunk, so ENOSPC hits
    // while the scratch files are being written.
    let full = std::fs::metadata(&filler).unwrap().len();
    std::fs::OpenOptions::new()
        .write(true)
        .open(&filler)
        .unwrap()
        .set_len(full.saturating_sub(256 * 1024))
        .unwrap();
    let error = CheckpointStore::open_managed_with_deltas(&path)
        .err()
        .expect("a spill chunk must not fit in 256 KiB");
    eprintln!("open with 256 KiB free: kind={:?} {error}", error.kind());
    assert_eq!(stages(&path), 0, "scratch removed after a mid-spill ENOSPC");
    assert_eq!(digest_files(&path), before, "store files unchanged");
    std::fs::remove_file(&filler).unwrap();
    let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
    for n in (0..12_000).step_by(97) {
        let key = format!("b{n:06}").into_bytes();
        assert_eq!(store.get(&key).unwrap(), Some(key));
    }
    assert_eq!(stages(&path), 0);
    eprintln!(
        "reopened after freeing space: {:?}",
        store.delta_open_timings()
    );
}
