//! Scratch probe for scripts/benchmarks/economy_scan_locality.py. The driver
//! copies it into `examples/` of a `git archive` export; it is not part of the
//! product tree. Fixture creation and reclaim use `economy_index_bench`.
//!
//! usage: scan_locality_probe scan <dir> <keys>
//!        scan_locality_probe update <dir> <keys> <from> <to>
//!
//! The store is opened as the server opens economy data by default (no inline
//! values): delta mode, reclaim reserve, group commit, maintenance worker.
use database_engine::{BatchOperation, CheckpointStore, DeltaMaintenanceWorker};
use sha2::{Digest, Sha256};
use std::error::Error;
use std::path::Path;
use std::sync::Arc;
use std::time::Instant;

type R<T> = Result<T, Box<dyn Error + Send + Sync>>;

// Same key as economy_index_bench.
fn key(n: usize) -> [u8; 16] {
    let mut k = [0; 16];
    k[..8].copy_from_slice(&(n as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15).to_be_bytes());
    k[8..].copy_from_slice(&(n as u64).to_be_bytes());
    k
}

/// A permutation of 0..keys (keys <= 2^20) by cycle walking, so the updated
/// set has no duplicates and no relation to key order. No allocation.
fn permuted(i: usize, keys: usize) -> usize {
    let mut x = i as u64;
    loop {
        x = x.wrapping_mul(0x6D2B5) & 0xF_FFFF;
        x ^= x >> 11;
        x = (x.wrapping_mul(0x9E375) + 0x5EED) & 0xF_FFFF;
        x ^= x >> 9;
        if (x as usize) < keys {
            return x as usize;
        }
    }
}

fn field(file: &str, name: &str) -> u64 {
    std::fs::read_to_string(file)
        .ok()
        .and_then(|s| {
            s.lines()
                .find(|l| l.starts_with(name))
                .and_then(|l| l.split_whitespace().nth(1)?.parse().ok())
        })
        .unwrap_or(0)
}
fn io() -> (u64, u64) {
    (
        field("/proc/self/io", "read_bytes:"),
        field("/proc/self/io", "write_bytes:"),
    )
}

fn open(dir: &Path) -> R<(Arc<CheckpointStore>, DeltaMaintenanceWorker)> {
    let store = Arc::new(CheckpointStore::open_managed_with_deltas(
        dir.join("store"),
    )?);
    store.set_delta_quota(Some(4 << 30))?;
    store.set_delta_group_commit(true)?;
    store.set_delta_reclaim_reserve(true)?;
    store.set_delta_reclaim_reserve_options(true, true)?;
    store.set_delta_inline_values(false)?;
    let worker = CheckpointStore::start_delta_maintenance_worker(&store)?;
    Ok((store, worker))
}

fn scan(dir: &Path) -> R<()> {
    let (r0, w0) = io();
    let start = Instant::now();
    let (store, worker) = open(dir)?;
    let open_s = start.elapsed().as_secs_f64();
    let (r1, _) = io();
    let start = Instant::now();
    let mut after: Option<Vec<u8>> = None;
    let mut total = 0;
    let mut digest = Sha256::new();
    loop {
        let page = store.scan(after.as_deref(), None, 1024)?;
        if page.is_empty() {
            break;
        }
        let mut prev = after.as_deref();
        for (key, value) in &page {
            if prev.is_some_and(|p| p >= key.as_slice()) {
                return Err("scan returned duplicate or out-of-order key".into());
            }
            prev = Some(key);
            for bytes in [key, value] {
                digest.update((bytes.len() as u64).to_le_bytes());
                digest.update(bytes);
            }
        }
        total += page.len();
        after = page.last().map(|(key, _)| key.clone());
    }
    let scan_s = start.elapsed().as_secs_f64();
    let (r2, w2) = io();
    let memory = store.checkpoint_memory_status()?;
    let (runs, overlay, tail) = (store.delta_runs()?, store.overlay_keys()?, store.tail_bytes()?);
    let status = worker.stop();
    println!(
        "{{\"scanned\":{total},\"sha256\":\"{:x}\",\"open_s\":{open_s:.4},\"scan_s\":{scan_s:.4},\"open_read_bytes\":{},\"scan_read_bytes\":{},\"write_bytes\":{},\"rss_kib\":{},\"peak_rss_kib\":{},\"cache_hits\":{},\"cache_misses\":{},\"delta_runs\":{runs},\"overlay_keys\":{overlay},\"tail_bytes\":{tail},\"worker_steps\":{},\"worker_errors\":{}}}",
        digest.finalize(),
        r1 - r0,
        r2 - r1,
        w2 - w0,
        field("/proc/self/status", "VmRSS:"),
        field("/proc/self/status", "VmHWM:"),
        memory.block_cache.hits,
        memory.block_cache.misses,
        status.steps,
        status.errors,
    );
    Ok(())
}

/// Puts version i+1 into key `permuted(i)` for i in from..to, in durable
/// batches of 1,000.
fn update(dir: &Path, keys: usize, from: usize, to: usize) -> R<()> {
    let (r0, w0) = io();
    let start = Instant::now();
    let (store, worker) = open(dir)?;
    for first in (from..to).step_by(1000) {
        let rows: Vec<([u8; 16], Vec<u8>)> = (first..(first + 1000).min(to))
            .map(|i| {
                let mut value = vec![0xa5; 64];
                value[..8].copy_from_slice(&(i as u64 + 1).to_be_bytes());
                (key(permuted(i, keys)), value)
            })
            .collect();
        let ops: Vec<_> = rows
            .iter()
            .map(|(key, value)| BatchOperation::Put { key, value })
            .collect();
        store.write_batch(&ops)?;
    }
    let seconds = start.elapsed().as_secs_f64();
    let status = worker.stop();
    let (r1, w1) = io();
    println!(
        "{{\"updated\":{},\"seconds\":{seconds:.3},\"read_bytes\":{},\"write_bytes\":{},\"peak_rss_kib\":{},\"delta_runs\":{},\"overlay_keys\":{},\"tail_bytes\":{},\"worker_steps\":{},\"merges\":{},\"folds\":{},\"worker_errors\":{}}}",
        to - from,
        r1 - r0,
        w1 - w0,
        field("/proc/self/status", "VmHWM:"),
        store.delta_runs()?,
        store.overlay_keys()?,
        store.tail_bytes()?,
        status.steps,
        status.merges,
        status.folds,
        status.errors,
    );
    Ok(())
}

fn main() -> R<()> {
    let a: Vec<String> = std::env::args().collect();
    let (dir, keys) = (Path::new(&a[2]), a[3].parse::<usize>()?);
    assert!(keys <= 1 << 20);
    match a[1].as_str() {
        "scan" => scan(dir),
        "update" => update(dir, keys, a[4].parse()?, a[5].parse()?),
        _ => Err("unknown phase".into()),
    }
}
