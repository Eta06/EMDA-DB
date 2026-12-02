//! Real process interruption (SIGKILL), separate from error injection: a
//! child writes, publishes and merges delta runs and is killed at random
//! points; every reopen must hold exactly the acknowledged writes.
use database_engine::{BatchOperation, CheckpointStore, Store};
use std::io::{BufRead, Write};
use std::path::Path;
use std::process::{Command, Stdio};
use std::time::Duration;

const BATCH: u64 = 50;

fn key(n: u64) -> Vec<u8> {
    format!("key-{:010}", n.wrapping_mul(2_654_435_761) % 10_000_000_000).into_bytes()
}

fn value(n: u64) -> Vec<u8> {
    n.to_le_bytes().to_vec()
}

fn child(path: &Path, start: u64) {
    let store = CheckpointStore::open_managed_with_deltas(path).unwrap();
    let mut out = std::io::stdout().lock();
    let mut n = start;
    loop {
        let keys: Vec<_> = (n..n + BATCH).map(key).collect();
        let values: Vec<_> = (n..n + BATCH).map(value).collect();
        let ops: Vec<_> = keys
            .iter()
            .zip(&values)
            .map(|(key, value)| BatchOperation::Put { key, value })
            .collect();
        store.write_batch(&ops).unwrap();
        n += BATCH;
        // Acknowledged: everything below `n` is durable.
        writeln!(out, "{n}").unwrap();
        out.flush().unwrap();
        if n % 1_000 == 0 {
            // A full chain whose merge exceeds the bound refuses further
            // runs; the writer then continues in the overlay.
            if let Err(error) = store.publish_delta() {
                assert_eq!(error.kind(), std::io::ErrorKind::Unsupported, "{error}");
            }
            if store.delta_runs().unwrap() >= 3 {
                // A merge beyond the verification bound is refused safely.
                let _ = store.merge_deltas();
            }
        }
    }
}

#[test]
fn killed_writers_keep_every_acknowledged_write() {
    if let Ok(dir) = std::env::var("EMDA_DELTA_KILL_CHILD") {
        let start = std::env::var("EMDA_DELTA_KILL_START")
            .unwrap()
            .parse()
            .unwrap();
        child(Path::new(&dir), start);
        return;
    }
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("store");
    {
        let store = Store::open(&path).unwrap();
        let digest = store.checkpoint_to(root.path().join("initial")).unwrap();
        drop(store);
        let checkpoint =
            CheckpointStore::open(&path, root.path().join("initial"), &digest).unwrap();
        checkpoint
            .rollover_managed(root.path().join("managed"))
            .unwrap();
    }
    let exe = std::env::current_exe().unwrap();
    let mut acknowledged = 0_u64;
    let mut seed = 0x9e37_79b9_u64;
    // Past 4 x 16,384 + 16,384 distinct keys, where merging within the
    // overlay bound used to stall the writer.
    let target = 4 * 16_384 + 16_384 + 5_000;
    let mut round = 0;
    while acknowledged < target {
        assert!(round < 80, "no progress past {acknowledged} keys");
        let mut child = Command::new(&exe)
            .args([
                "--exact",
                "killed_writers_keep_every_acknowledged_write",
                "--nocapture",
            ])
            .env("EMDA_DELTA_KILL_CHILD", &path)
            .env("EMDA_DELTA_KILL_START", acknowledged.to_string())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        std::thread::sleep(Duration::from_millis(150 + seed % 900));
        child.kill().unwrap();
        child.wait().unwrap();
        let output = std::io::BufReader::new(child.stdout.take().unwrap());
        for line in output.lines() {
            if let Ok(n) = line.unwrap().trim().parse::<u64>() {
                acknowledged = acknowledged.max(n);
            }
        }
        // Reopen: every acknowledged key is present with its value, and the
        // only other keys are from the one batch that may have been in flight.
        let opened = std::time::Instant::now();
        let store = CheckpointStore::open_managed_with_deltas(&path)
            .unwrap_or_else(|error| panic!("round {round}: reopen failed: {error}"));
        for n in 0..acknowledged {
            assert_eq!(
                store.get(&key(n)).unwrap(),
                Some(value(n)),
                "round {round} key {n}"
            );
        }
        let mut present = acknowledged;
        while store.get(&key(present)).unwrap().is_some() {
            present += 1;
        }
        assert!(present - acknowledged <= BATCH, "round {round}");
        for n in present..present + 2 * BATCH {
            assert!(
                store.get(&key(n)).unwrap().is_none(),
                "round {round} key {n}"
            );
        }
        // A batch is atomic: all of the in-flight one or none of it.
        assert!(
            present == acknowledged || present == acknowledged + BATCH,
            "round {round}"
        );
        acknowledged = present;
        eprintln!(
            "round {round}: {acknowledged} keys, {} runs, open {:?}, dir entries {}, log {} bytes",
            store.delta_runs().unwrap(),
            opened.elapsed(),
            std::fs::read_dir(&path).unwrap().count(),
            std::fs::metadata(path.join("records.log")).unwrap().len()
        );
        round += 1;
    }
}
