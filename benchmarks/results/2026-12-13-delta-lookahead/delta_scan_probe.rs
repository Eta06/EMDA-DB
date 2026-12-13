//! Run as an example in a private archive of database-engine.
//! Usage: cargo run --offline --locked --release --example delta_scan_probe -- [repetitions]
//! Each case gets one verified warmup per page size before the timed scans.

use database_engine::{BatchOperation, CheckpointStore, Entry, Store};
use std::error::Error;
use std::fs;
use std::io;
use std::path::Path;
use std::time::{Duration, Instant};

const GROUPS: u64 = 12;
const LIVE_PER_GROUP: u64 = 16;
const DELETES_PER_GROUP: u64 = 1_000;
const GROUP_SIZE: u64 = LIVE_PER_GROUP + DELETES_PER_GROUP;
const RUN_ENTRIES: u64 = GROUPS * GROUP_SIZE;
const BATCH_SIZE: u64 = 1_000;
const PAGE_SIZES: [usize; 2] = [1024, 16];

// For EMDADLT2 a single block plus its header, directory entry and trailer
// is less than 8 KiB even with the maximum key size.
const SINGLE_BLOCK_FILE_BOUND: u64 = 8 * 1024;

#[derive(Clone, Copy)]
enum Case {
    TombstoneGaps,
    FullyLive,
}

impl Case {
    fn name(self) -> &'static str {
        match self {
            Self::TombstoneGaps => "tombstone_gaps",
            Self::FullyLive => "fully_live",
        }
    }

    fn is_live(self, id: u64) -> bool {
        match self {
            Self::TombstoneGaps => id % GROUP_SIZE < LIVE_PER_GROUP,
            Self::FullyLive => true,
        }
    }
}

fn row(id: u64) -> ([u8; 8], [u8; 16]) {
    let key = id.to_be_bytes();
    let mut value = [0; 16];
    value[..8].copy_from_slice(&key);
    value[8..].copy_from_slice(&(!id).to_be_bytes());
    (key, value)
}

fn prepare(root: &Path, case: Case) -> io::Result<CheckpointStore> {
    let path = root.join("store");
    let initial = root.join("initial");
    let store = Store::open(&path)?;
    let digest = store.checkpoint_to(&initial)?;
    drop(store);
    let store = CheckpointStore::open(&path, &initial, &digest)?;
    store.rollover_managed(root.join("managed"))?;
    drop(store);

    let store = CheckpointStore::open_managed_with_deltas(&path)?;
    assert_eq!(store.checkpoint_memory_status()?.blocks, 0);
    for start in (0..RUN_ENTRIES).step_by(BATCH_SIZE as usize) {
        let rows: Vec<_> = (start..(start + BATCH_SIZE).min(RUN_ENTRIES))
            .map(row)
            .collect();
        let operations: Vec<_> = rows
            .iter()
            .enumerate()
            .map(|(index, (key, value))| {
                if case.is_live(start + index as u64) {
                    BatchOperation::Put { key, value }
                } else {
                    BatchOperation::Delete { key }
                }
            })
            .collect();
        store.write_batch(&operations)?;
    }
    assert_eq!(store.overlay_keys()? as u64, RUN_ENTRIES);
    assert_eq!(store.delta_runs()?, 0, "unexpected automatic publication");
    store.publish_delta()?;
    drop(store);

    CheckpointStore::open_managed_with_deltas(&path)
}

fn run_file_bytes(root: &Path) -> io::Result<u64> {
    let mut runs = Vec::new();
    for entry in fs::read_dir(root.join("store"))? {
        let entry = entry?;
        if entry
            .path()
            .extension()
            .is_some_and(|ext| ext == "emda-run")
        {
            runs.push(entry.metadata()?.len());
        }
    }
    assert_eq!(runs.len(), 1, "expected one on-disk delta run");
    let bytes = runs[0];
    // Each entry uses an eight-byte key and 18 bytes of encoded metadata.
    assert!(bytes >= RUN_ENTRIES * (8 + 18), "run lost entries");
    assert!(
        bytes > SINGLE_BLOCK_FILE_BOUND,
        "expected a multi-block run"
    );
    Ok(bytes)
}

struct Scan {
    elapsed: Duration,
    calls: usize,
    entries: usize,
    payload_bytes: usize,
}

fn full_scan(store: &CheckpointStore, limit: usize, expected: &[Entry]) -> io::Result<Scan> {
    let mut entries: Vec<Entry> = Vec::with_capacity(expected.len());
    let mut calls = 0;
    let start = Instant::now();
    loop {
        let after = entries.last().map(|(key, _)| key.as_slice());
        let mut page = store.scan(after, None, limit)?;
        calls += 1;
        if page.is_empty() {
            break;
        }
        assert!(page.len() <= limit, "oversized page at page={limit}");
        assert!(
            entries.len() + page.len() <= expected.len(),
            "scan returned extra rows at page={limit}"
        );
        entries.append(&mut page);
    }
    let elapsed = start.elapsed();

    assert_eq!(entries.len(), expected.len(), "scan count at page={limit}");
    let mut payload_bytes = 0;
    for (index, (entry, want)) in entries.iter().zip(expected).enumerate() {
        assert_eq!(entry, want, "scan mismatch at page={limit}, row={index}");
        payload_bytes += entry.0.len() + entry.1.len();
    }
    Ok(Scan {
        elapsed,
        calls,
        entries: entries.len(),
        payload_bytes,
    })
}

fn benchmark(case: Case, repetitions: usize) -> io::Result<()> {
    let root = tempfile::Builder::new().prefix("delta-scan-").tempdir()?;
    let name = case.name();
    let setup_start = Instant::now();
    let store = prepare(root.path(), case)?;
    let run_bytes = run_file_bytes(root.path())?;
    let log_bytes = fs::metadata(root.path().join("store/records.log"))?.len();
    let (runs, base_blocks, overlay_keys, tail_bytes) = (
        store.delta_runs()?,
        store.checkpoint_memory_status()?.blocks,
        store.overlay_keys()?,
        store.tail_bytes()?,
    );
    assert_eq!((runs, base_blocks, overlay_keys, tail_bytes), (1, 0, 0, 0));
    let expected: Vec<Entry> = (0..RUN_ENTRIES)
        .filter(|&id| case.is_live(id))
        .map(row)
        .map(|(key, value)| (key.to_vec(), value.to_vec()))
        .collect();
    let deletes = RUN_ENTRIES as usize - expected.len();
    println!(
        "fixture case={name} live={} tombstones={deletes} delta_runs={runs} \
         run_bytes={run_bytes} log_bytes={log_bytes} base_blocks={base_blocks} \
         overlay_keys={overlay_keys} tail_bytes={tail_bytes} setup_ms={:.3}",
        expected.len(),
        setup_start.elapsed().as_secs_f64() * 1_000.0
    );
    for page in PAGE_SIZES {
        full_scan(&store, page, &expected)?;
        for rep in 1..=repetitions {
            let scan = full_scan(&store, page, &expected)?;
            println!(
                "scan case={name} page={page} rep={rep} scan_calls={} entries={} \
                 payload_bytes={} elapsed_ms={:.3} verified=true",
                scan.calls,
                scan.entries,
                scan.payload_bytes,
                scan.elapsed.as_secs_f64() * 1_000.0
            );
        }
    }
    Ok(())
}

fn main() -> Result<(), Box<dyn Error>> {
    let mut args = std::env::args().skip(1);
    let repetitions = args
        .next()
        .map(|arg| arg.parse())
        .transpose()?
        .unwrap_or(10);
    if repetitions == 0 || args.next().is_some() {
        return Err("usage: delta_scan_probe [positive repetition count]".into());
    }
    for case in [Case::TombstoneGaps, Case::FullyLive] {
        benchmark(case, repetitions)?;
    }
    Ok(())
}
