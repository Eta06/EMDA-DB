//! Economy-profile measurement (resource counters require Linux): one fixture per engine, then
//! separate processes for cold/warm reads, durable single-key writes with
//! automatic rollover, and exact verification after reopen.
//!
//! usage: economy_index_bench <store|checkpoint|economy|economy-inline|economy-point|sqlite> <dir> <keys>
//!          <prepare|read|read-base|read-stream|cache-read|write-same|write-distinct|verify>
//!
//! Keys are 16 bytes, values 64 bytes. Writes are single durable operations
//! from one client. `write-same` updates a hot set of 1,000 keys and
//! `write-distinct` updates (80%) or deletes (20%) uniformly random keys.
//! `verify` replays both write workloads in a model and compares every key.
use database_engine::{BatchOperation, CheckpointStore, Store};
use std::collections::HashMap;
use std::error::Error;
use std::path::Path;
use std::time::Instant;

type R<T> = Result<T, Box<dyn Error + Send + Sync>>;
const VALUE_BYTES: usize = 64;
const READS: usize = 20_000;
const HOT_KEYS: usize = 1_000;
const SAME_WRITES: usize = 20_000;
const DISTINCT_WRITES: usize = 100_000;
const MAINT_OPS: usize = 40_000;

fn key(n: usize) -> [u8; 16] {
    let mut k = [0; 16];
    k[..8].copy_from_slice(&(n as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15).to_be_bytes());
    k[8..].copy_from_slice(&(n as u64).to_be_bytes());
    k
}

fn base_value(n: usize) -> Vec<u8> {
    vec![(n % 251) as u8; VALUE_BYTES]
}

fn versioned_value(version: u64) -> Vec<u8> {
    let mut v = vec![0xa5; VALUE_BYTES];
    v[..8].copy_from_slice(&version.to_be_bytes());
    v
}

struct Rng(u64);
impl Rng {
    fn next(&mut self, n: usize) -> usize {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        (self.0 % n as u64) as usize
    }
}

#[derive(Clone, Copy)]
enum Op {
    Put(usize, u64),
    Delete(usize),
}

/// The deterministic write workloads. Versions are unique across both.
fn workload(name: &str, keys: usize) -> Vec<Op> {
    match name {
        "write-same" => {
            let mut rng = Rng(0x5eed_0001);
            (0..SAME_WRITES)
                .map(|i| Op::Put(rng.next(HOT_KEYS) * (keys / HOT_KEYS), i as u64 + 1))
                .collect()
        }
        // 40,000 distinct keys: the last 20,000 base keys (every fifth
        // deleted) and 20,000 new keys, so maintenance runs about twice.
        "maint" => (0..MAINT_OPS)
            .map(|i| {
                let n = keys - MAINT_OPS / 2 + i;
                if n < keys && i % 5 == 0 {
                    Op::Delete(n)
                } else {
                    Op::Put(n, (SAME_WRITES + DISTINCT_WRITES + i) as u64 + 1)
                }
            })
            .collect(),
        "write-distinct" => {
            let mut rng = Rng(0x5eed_0002);
            (0..DISTINCT_WRITES)
                .map(|i| {
                    let n = rng.next(keys);
                    if rng.next(5) == 0 {
                        Op::Delete(n)
                    } else {
                        Op::Put(n, (SAME_WRITES + i) as u64 + 1)
                    }
                })
                .collect()
        }
        _ => unreachable!(),
    }
}

fn proc_field(file: &str, field: &str) -> u64 {
    std::fs::read_to_string(file)
        .ok()
        .and_then(|s| {
            s.lines()
                .find(|l| l.starts_with(field))
                .and_then(|l| l.split_whitespace().nth(1)?.parse().ok())
        })
        .unwrap_or(0)
}
fn rss_mib() -> f64 {
    proc_field("/proc/self/status", "VmRSS:") as f64 / 1024.0
}
fn peak_mib() -> f64 {
    proc_field("/proc/self/status", "VmHWM:") as f64 / 1024.0
}
fn io() -> (u64, u64) {
    (
        proc_field("/proc/self/io", "read_bytes:"),
        proc_field("/proc/self/io", "write_bytes:"),
    )
}

fn summary(mut d: Vec<f64>) -> String {
    d.sort_by(f64::total_cmp);
    let at = |q: f64| d[((d.len() - 1) as f64 * q).round() as usize];
    let mean = d.iter().sum::<f64>() / d.len() as f64;
    format!(
        "p10_us={:.2} p25_us={:.2} p50_us={:.2} p75_us={:.2} p90_us={:.2} p99_us={:.2} max_us={:.1} mean_us={mean:.2}",
        at(0.1),
        at(0.25),
        at(0.5),
        at(0.75),
        at(0.9),
        at(0.99),
        d[d.len() - 1]
    )
}

enum Engine {
    Store(Store),
    Checkpoint(CheckpointStore),
    /// The economy profile as the server opens it: delta mode with the
    /// reclaim reserve (fold bound and lookups), group commit and the
    /// maintenance worker.
    Economy(
        std::sync::Arc<CheckpointStore>,
        #[allow(dead_code)] // Kept to run maintenance while open.
        database_engine::DeltaMaintenanceWorker,
    ),
    Sqlite(rusqlite::Connection),
}

fn open_economy(dir: &Path, inline: bool, point_reads: bool) -> R<Engine> {
    let path = dir.join("store");
    let store = std::sync::Arc::new(if point_reads {
        CheckpointStore::open_managed_with_delta_point_reads(path)?
    } else {
        CheckpointStore::open_managed_with_deltas(path)?
    });
    store.set_delta_quota(Some(ECONOMY_QUOTA))?;
    store.set_delta_group_commit(true)?;
    store.set_delta_reclaim_reserve(true)?;
    store.set_delta_reclaim_reserve_options(true, true)?;
    store.set_delta_inline_values(inline)?;
    // Diagnostic: the verified-block cache limit (default 8 MiB), to see
    // how much of the cgroup's memory it should leave to the page cache.
    if point_reads {
        store.set_checkpoint_block_cache_limit(0)?;
    } else if let Some(limit) = std::env::var("EMDA_BENCH_BLOCK_CACHE_BYTES")
        .ok()
        .and_then(|value| value.parse().ok())
    {
        store.set_checkpoint_block_cache_limit(limit)?;
    }
    let worker = CheckpointStore::start_delta_maintenance_worker(&store)?;
    Ok(Engine::Economy(store, worker))
}

/// A quota large enough that no write in these workloads is refused.
const ECONOMY_QUOTA: u64 = 4 << 30;

impl Engine {
    fn open(kind: &str, dir: &Path) -> R<Self> {
        Ok(match kind {
            "store" => Engine::Store(Store::open(dir.join("store"))?),
            "checkpoint" => Engine::Checkpoint(CheckpointStore::open_managed(dir.join("store"))?),
            "delta" => Engine::Checkpoint(CheckpointStore::open_managed_with_deltas(
                dir.join("store"),
            )?),
            "economy" => open_economy(dir, false, false)?,
            "economy-inline" => open_economy(dir, true, false)?,
            "economy-point" => open_economy(dir, true, true)?,
            "sqlite" => {
                let c = rusqlite::Connection::open(dir.join("kv.sqlite"))?;
                c.pragma_update(None, "journal_mode", "WAL")?;
                c.pragma_update(None, "synchronous", "FULL")?;
                Engine::Sqlite(c)
            }
            _ => return Err("unknown engine".into()),
        })
    }
    fn get(&self, k: &[u8]) -> R<Option<Vec<u8>>> {
        Ok(match self {
            Engine::Store(s) => s.get(k)?,
            Engine::Checkpoint(s) => s.get(k)?,
            Engine::Economy(s, _) => s.get(k)?,
            Engine::Sqlite(c) => {
                let mut st = c.prepare_cached("SELECT v FROM kv WHERE k = ?1")?;
                let mut rows = st.query([k])?;
                match rows.next()? {
                    Some(row) => Some(row.get(0)?),
                    None => None,
                }
            }
        })
    }
    fn put(&self, k: &[u8], v: &[u8]) -> R<()> {
        match self {
            Engine::Store(s) => s.put(k, v)?,
            Engine::Checkpoint(s) => s.put(k, v)?,
            Engine::Economy(s, _) => s.put(k, v)?,
            Engine::Sqlite(c) => {
                c.prepare_cached("INSERT OR REPLACE INTO kv (k, v) VALUES (?1, ?2)")?
                    .execute(rusqlite::params![k, v])?;
            }
        }
        Ok(())
    }
    fn delete(&self, k: &[u8]) -> R<()> {
        match self {
            Engine::Store(s) => s.delete(k)?,
            Engine::Checkpoint(s) => s.delete(k)?,
            Engine::Economy(s, _) => s.delete(k)?,
            Engine::Sqlite(c) => {
                c.prepare_cached("DELETE FROM kv WHERE k = ?1")?
                    .execute([k])?;
            }
        }
        Ok(())
    }
    fn cache(&self) -> String {
        let status = match self {
            Engine::Checkpoint(s) => Some(s.checkpoint_memory_status()),
            Engine::Economy(s, _) => Some(s.checkpoint_memory_status()),
            _ => None,
        };
        match status {
            Some(status) => match status {
                Ok(m) => format!(
                    "blocks={} directory_kib={:.0} cache_hits={} cache_misses={} cached_mib={:.1} requested_block_bytes={} effective_block_bytes={}",
                    m.blocks,
                    m.directory_bytes as f64 / 1024.0,
                    m.block_cache.hits,
                    m.block_cache.misses,
                    m.block_cache.cached_bytes as f64 / 1048576.0,
                    m.requested_block_bytes,
                    m.effective_block_bytes
                ),
                Err(e) => format!("status_error={e}"),
            },
            None => String::new(),
        }
    }
    fn scan_all(&self) -> R<(usize, String)> {
        use sha2::{Digest, Sha256};
        let mut after: Option<Vec<u8>> = None;
        let mut total = 0;
        let mut digest = Sha256::new();
        loop {
            let page = match self {
                Engine::Store(s) => s.scan(after.as_deref(), None, 1024)?,
                Engine::Checkpoint(s) => s.scan(after.as_deref(), None, 1024)?,
                Engine::Economy(s, _) => s.scan(after.as_deref(), None, 1024)?,
                Engine::Sqlite(c) => {
                    let mut st =
                        c.prepare_cached("SELECT k, v FROM kv WHERE k > ?1 ORDER BY k LIMIT 1024")?;
                    let start = after.as_deref().unwrap_or_default();
                    let rows = st.query_map([start], |r| Ok((r.get(0)?, r.get(1)?)))?;
                    rows.collect::<Result<_, _>>()?
                }
            };
            if page.is_empty() {
                return Ok((total, format!("{:x}", digest.finalize())));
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
    }
    fn overlay_keys(&self) -> Option<usize> {
        match self {
            Engine::Checkpoint(s) => s.overlay_keys().ok(),
            Engine::Economy(s, _) => s.overlay_keys().ok(),
            _ => None,
        }
    }
}

fn prepare(kind: &str, dir: &Path, keys: usize) -> R<()> {
    let start = Instant::now();
    if kind == "sqlite" {
        let mut c = rusqlite::Connection::open(dir.join("kv.sqlite"))?;
        c.pragma_update(None, "journal_mode", "WAL")?;
        c.pragma_update(None, "synchronous", "FULL")?;
        c.execute_batch("CREATE TABLE kv (k BLOB PRIMARY KEY, v BLOB NOT NULL) WITHOUT ROWID")?;
        for s in (0..keys).step_by(1000) {
            let tx = c.transaction()?;
            {
                let mut st = tx.prepare_cached("INSERT INTO kv (k, v) VALUES (?1, ?2)")?;
                for n in s..(s + 1000).min(keys) {
                    st.execute(rusqlite::params![&key(n)[..], base_value(n)])?;
                }
            }
            tx.commit()?;
        }
        c.execute_batch("PRAGMA wal_checkpoint(TRUNCATE)")?;
    } else {
        let store = Store::open(dir.join("store"))?;
        for s in (0..keys).step_by(1000) {
            let ks: Vec<_> = (s..(s + 1000).min(keys)).map(key).collect();
            let vs: Vec<_> = (s..(s + 1000).min(keys)).map(base_value).collect();
            let ops: Vec<_> = ks
                .iter()
                .zip(&vs)
                .map(|(k, v)| BatchOperation::Put { key: k, value: v })
                .collect();
            store.write_batch(&ops)?;
        }
        if kind == "checkpoint" || kind.starts_with("economy") {
            let digest = store.checkpoint_to(dir.join("initial.checkpoint"))?;
            drop(store);
            let cs =
                CheckpointStore::open(dir.join("store"), dir.join("initial.checkpoint"), &digest)?;
            cs.rollover_managed(dir.join("managed.checkpoint"))?;
            if kind == "checkpoint" {
                cs.enable_automatic_checkpoints()?;
            }
        }
    }
    println!(
        "phase=prepare engine={kind} keys={keys} seconds={:.2} rss_mib={:.1} peak_mib={:.1}",
        start.elapsed().as_secs_f64(),
        rss_mib(),
        peak_mib()
    );
    Ok(())
}

/// Drops the page cache of every fixture file (Linux), so the next reads
/// are physically cold even though the engine is already open.
fn evict(dir: &Path) -> R<()> {
    #[cfg(target_os = "linux")]
    for entry in std::fs::read_dir(dir)? {
        let path = entry?.path();
        if path.is_dir() {
            evict(&path)?;
        } else if path.is_file() {
            let file = std::fs::File::open(&path)?;
            rustix::fs::fadvise(&file, 0, None, rustix::fs::Advice::DontNeed)?;
        }
    }
    let _ = dir;
    Ok(())
}

/// Passes: first read after a cold open, then the same keys after evicting
/// the fixture's page cache in process (physically cold), then warm.
/// Grows an economy store from empty: a Store only creates the empty log and
/// first checkpoint, then CheckpointStore with a managed selection and
/// automatic rollover receives every key in 1,000-key atomic batches.
fn grow(dir: &Path, keys: usize) -> R<()> {
    {
        let store = Store::open(dir.join("store"))?;
        let digest = store.checkpoint_to(dir.join("initial.checkpoint"))?;
        drop(store);
        let cs = CheckpointStore::open(dir.join("store"), dir.join("initial.checkpoint"), &digest)?;
        cs.rollover_managed(dir.join("managed.checkpoint"))?;
        cs.enable_automatic_checkpoints()?;
    }
    let cs = CheckpointStore::open_managed(dir.join("store"))?;
    let (r0, w0) = io();
    let start = Instant::now();
    let mut pauses = Vec::new();
    let mut rollovers = 0;
    let mut last = cs.overlay_keys()?;
    for s in (0..keys).step_by(1000) {
        let ks: Vec<_> = (s..(s + 1000).min(keys)).map(key).collect();
        let vs: Vec<_> = (s..(s + 1000).min(keys)).map(base_value).collect();
        let ops: Vec<_> = ks
            .iter()
            .zip(&vs)
            .map(|(k, v)| BatchOperation::Put { key: k, value: v })
            .collect();
        let t = Instant::now();
        cs.write_batch(&ops)?;
        pauses.push(t.elapsed().as_nanos() as f64 / 1000.0);
        let now = cs.overlay_keys()?;
        if now < last {
            rollovers += 1;
        }
        last = now;
    }
    let seconds = start.elapsed().as_secs_f64();
    let (r1, w1) = io();
    let app = keys as f64 * (16 + VALUE_BYTES) as f64;
    println!(
        "phase=grow engine=checkpoint keys={keys} seconds={seconds:.1} keys_per_s={:.0} batch[{}] rollovers={rollovers} disk_write_mib={:.1} write_amp={:.1} disk_read_mib={:.1} rss_mib={:.1} peak_mib={:.1} {}",
        keys as f64 / seconds,
        summary(pauses),
        (w1 - w0) as f64 / 1048576.0,
        (w1 - w0) as f64 / app,
        (r1 - r0) as f64 / 1048576.0,
        rss_mib(),
        peak_mib(),
        Engine::Checkpoint(cs).cache()
    );
    Ok(())
}

fn dir_bytes(dir: &Path) -> u64 {
    std::fs::read_dir(dir)
        .map(|entries| {
            entries
                .filter_map(Result::ok)
                .filter_map(|entry| entry.metadata().ok())
                .filter(|meta| meta.is_file())
                .map(|meta| meta.len())
                .sum()
        })
        .unwrap_or(0)
}

/// Diagnostic: grows a delta-mode store from empty. Overlay-full commits
/// publish runs (and, with `EMDA_BENCH_PUBLISH_EVERY`, explicit small runs);
/// after each publication the maintenance policy runs until idle, merging
/// and folding runs into the base. Every maintenance step is timed apart
/// from client writes, which are timed end to end.
fn grow_delta(dir: &Path, keys: usize) -> R<()> {
    let every: Option<usize> = std::env::var("EMDA_BENCH_PUBLISH_EVERY")
        .ok()
        .and_then(|value| value.parse().ok());
    {
        let store = Store::open(dir.join("store"))?;
        let digest = store.checkpoint_to(dir.join("initial.checkpoint"))?;
        drop(store);
        let cs = CheckpointStore::open(dir.join("store"), dir.join("initial.checkpoint"), &digest)?;
        cs.rollover_managed(dir.join("managed.checkpoint"))?;
    }
    let store_dir = dir.join("store");
    let cs = CheckpointStore::open_managed_with_deltas(&store_dir)?;
    let (r0, w0) = io();
    let start = Instant::now();
    let mut batches = Vec::new();
    let (mut merges, mut folds) = (Vec::new(), Vec::new());
    let mut runs = cs.delta_runs()?;
    let mut max_dir = 0_u64;
    let mut max_runs = 0;
    for s in (0..keys).step_by(1000) {
        let ks: Vec<_> = (s..(s + 1000).min(keys)).map(key).collect();
        let vs: Vec<_> = (s..(s + 1000).min(keys)).map(base_value).collect();
        let ops: Vec<_> = ks
            .iter()
            .zip(&vs)
            .map(|(k, v)| BatchOperation::Put { key: k, value: v })
            .collect();
        let t = Instant::now();
        cs.write_batch(&ops)?;
        if every.is_some_and(|every| (s + 1000) % every == 0) {
            cs.publish_delta()?;
        }
        batches.push(t.elapsed().as_nanos() as f64 / 1000.0);
        let now = cs.delta_runs()?;
        max_runs = max_runs.max(now);
        if now != runs {
            loop {
                let t = Instant::now();
                let outcome = cs.run_delta_maintenance()?;
                let micros = t.elapsed().as_nanos() as f64 / 1000.0;
                match outcome {
                    database_engine::MaintenanceOutcome::Merged { .. } => merges.push(micros),
                    database_engine::MaintenanceOutcome::Folded { .. } => {
                        folds.push(micros);
                        // Old and new base on disk together, before cleanup.
                        max_dir = max_dir.max(dir_bytes(&store_dir));
                        cs.cleanup_delta_orphans()?;
                    }
                    _ => break,
                }
            }
            runs = cs.delta_runs()?;
        }
        max_dir = max_dir.max(dir_bytes(&store_dir));
    }
    let seconds = start.elapsed().as_secs_f64();
    let (r1, w1) = io();
    let app = keys as f64 * (16 + VALUE_BYTES) as f64;
    let max = |v: &[f64]| v.iter().copied().fold(0.0, f64::max);
    println!(
        "phase=grow-delta keys={keys} publish_every={every:?} seconds={seconds:.1} keys_per_s={:.0} client_batch[{}] merges={} merge_max_us={:.0} merge_total_s={:.2} folds={} fold_max_us={:.0} fold_total_s={:.2} max_runs={max_runs} max_store_dir_mib={:.1} disk_write_mib={:.1} write_amp={:.1} disk_read_mib={:.1} rss_mib={:.1} peak_mib={:.1} runs={runs}",
        keys as f64 / seconds,
        summary(batches),
        merges.len(),
        max(&merges),
        merges.iter().sum::<f64>() / 1e6,
        folds.len(),
        max(&folds),
        folds.iter().sum::<f64>() / 1e6,
        max_dir as f64 / 1048576.0,
        (w1 - w0) as f64 / 1048576.0,
        (w1 - w0) as f64 / app,
        (r1 - r0) as f64 / 1048576.0,
        rss_mib(),
        peak_mib(),
    );
    let removed = cs.cleanup_delta_orphans()?;
    println!(
        "cleanup runs={} stages={}",
        removed.runs.len(),
        removed.stages.len()
    );
    Ok(())
}

fn proc_cpu_ticks() -> u64 {
    std::fs::read_to_string("/proc/self/stat")
        .ok()
        .and_then(|stat| {
            let fields: Vec<String> = stat
                .rsplit_once(')')?
                .1
                .split_whitespace()
                .map(str::to_owned)
                .collect();
            Some(fields.get(11)?.parse::<u64>().ok()? + fields.get(12)?.parse::<u64>().ok()?)
        })
        .unwrap_or(0)
}

/// Diagnostic: grows a delta-mode store from empty with the background
/// maintenance worker. Client latency is end to end per 1,000-key batch,
/// including any wait for capacity; the worker's steps are reported apart.
#[allow(clippy::too_many_arguments)]
fn report_worker(
    phase: &str,
    ops: usize,
    every: Option<usize>,
    seconds: f64,
    client: Vec<f64>,
    max_runs: usize,
    status: &database_engine::DeltaWorkerStatus,
    (r0, w0): (u64, u64),
    cpu0: u64,
) {
    let (r1, w1) = io();
    let cpu = proc_cpu_ticks() - cpu0;
    let app = ops as f64 * (16 + VALUE_BYTES) as f64;
    println!(
        "phase={phase} ops={ops} publish_every={every:?} fold_at={:?} cached_prefix={} seconds={seconds:.1} ops_per_s={:.0} client_end_to_end[{}] refused=0 max_runs={max_runs} worker_steps={} merges={} folds={} stale={} errors={} worker_busy_s={:.2} worker_longest_step_ms={:.0} worker_cpu_ticks={} worker_read_mib={:.1} worker_write_mib={:.1} fold_busy_s={:.2} longest_fold_ms={:.0} fold_read_mib={:.1} fold_write_mib={:.1} waits={} rejections={} process_cpu_ticks={cpu} disk_write_mib={:.1} write_amp={:.1} disk_read_mib={:.1} rss_mib={:.1} peak_mib={:.1} last_error={:?}",
        std::env::var("EMDA_PROBE_FOLD_AT").ok(),
        std::env::var_os("EMDA_PROBE_FOLD_CACHED_PREFIX").is_some(),
        ops as f64 / seconds,
        summary(client),
        status.steps,
        status.merges,
        status.folds,
        status.stale,
        status.errors,
        status.busy.as_secs_f64(),
        status.longest_step.as_secs_f64() * 1000.0,
        status.cpu_ticks,
        status.read_bytes as f64 / 1048576.0,
        status.write_bytes as f64 / 1048576.0,
        status.fold_busy.as_secs_f64(),
        status.longest_fold.as_secs_f64() * 1000.0,
        status.fold_read_bytes as f64 / 1048576.0,
        status.fold_write_bytes as f64 / 1048576.0,
        status.waits,
        status.rejections,
        (w1 - w0) as f64 / 1048576.0,
        (w1 - w0) as f64 / app,
        (r1 - r0) as f64 / 1048576.0,
        rss_mib(),
        peak_mib(),
        status.last_error,
    );
}

/// The final state of key `n` after churn round `round`: deleted for about
/// one key in five, otherwise a value naming the round.
fn churn_state(n: usize, round: usize) -> Option<Vec<u8>> {
    let mixed =
        (n as u64 ^ (round as u64).wrapping_mul(0x9E37_79B9)).wrapping_mul(0x2545_F491_4F6C_DD1D);
    (mixed % 5 != 0).then(|| {
        let mut value = vec![0x3c; VALUE_BYTES];
        value[..8].copy_from_slice(&(round as u64 + 1).to_be_bytes());
        value[8..16].copy_from_slice(&(n as u64).to_be_bytes());
        value
    })
}

fn churn_rounds() -> usize {
    std::env::var("EMDA_BENCH_CHURN_ROUNDS")
        .ok()
        .and_then(|value| value.parse().ok())
        .unwrap_or(2)
}

/// Diagnostic: updates and deletes over the fixed key set of a store grown
/// with `grow-worker`, with the background worker; each round touches every
/// key once in hashed order, in 1,000-operation atomic batches.
fn churn_worker(dir: &Path, keys: usize) -> R<()> {
    let store_dir = dir.join("store");
    let cs = std::sync::Arc::new(CheckpointStore::open_managed_with_deltas(&store_dir)?);
    let worker = CheckpointStore::start_delta_maintenance_worker(&cs)?;
    let rounds = churn_rounds();
    let (r0, w0) = io();
    let cpu0 = proc_cpu_ticks();
    let start = Instant::now();
    let mut client = Vec::new();
    let mut max_runs = 0;
    for round in 0..rounds {
        for s in (0..keys).step_by(1000) {
            let ks: Vec<_> = (s..(s + 1000).min(keys)).map(key).collect();
            let vs: Vec<_> = (s..(s + 1000).min(keys))
                .map(|n| churn_state(n, round))
                .collect();
            let ops: Vec<_> = ks
                .iter()
                .zip(&vs)
                .map(|(k, v)| match v {
                    Some(value) => BatchOperation::Put { key: k, value },
                    None => BatchOperation::Delete { key: k },
                })
                .collect();
            let t = Instant::now();
            let result = cs.write_batch(&ops);
            client.push(t.elapsed().as_nanos() as f64 / 1000.0);
            if let Err(error) = result {
                return Err(format!("write refused in round {round} at {s}: {error}").into());
            }
            max_runs = max_runs.max(cs.delta_runs()?);
        }
    }
    let seconds = start.elapsed().as_secs_f64();
    let status = worker.stop();
    report_worker(
        "churn-worker",
        keys * rounds,
        None,
        seconds,
        client,
        max_runs,
        &status,
        (r0, w0),
        cpu0,
    );
    let removed = cs.cleanup_delta_orphans()?;
    println!(
        "cleanup runs={} stages={}",
        removed.runs.len(),
        removed.stages.len()
    );
    Ok(())
}

/// Compares every key with its state after the last churn round.
fn verify_churn(dir: &Path, keys: usize) -> R<()> {
    let start = Instant::now();
    let cs = CheckpointStore::open_managed_with_deltas(dir.join("store"))?;
    let open_s = start.elapsed().as_secs_f64();
    if let Some(timings) = cs.delta_open_timings() {
        println!("open_timings {timings:?}");
    }
    let last = churn_rounds() - 1;
    let (mut present, mut deleted) = (0usize, 0usize);
    for n in 0..keys {
        let want = churn_state(n, last);
        if cs.get(&key(n))? != want {
            return Err(format!("mismatch at key {n}").into());
        }
        if want.is_some() {
            present += 1;
        } else {
            deleted += 1;
        }
    }
    println!(
        "phase=verify-churn keys={keys} open_s={open_s:.3} verify_s={:.1} present={present} deleted={deleted} peak_mib={:.1} result=exact",
        start.elapsed().as_secs_f64(),
        peak_mib()
    );
    Ok(())
}

fn grow_worker(dir: &Path, keys: usize) -> R<()> {
    let every: Option<usize> = std::env::var("EMDA_BENCH_PUBLISH_EVERY")
        .ok()
        .and_then(|value| value.parse().ok());
    {
        let store = Store::open(dir.join("store"))?;
        let digest = store.checkpoint_to(dir.join("initial.checkpoint"))?;
        drop(store);
        let cs = CheckpointStore::open(dir.join("store"), dir.join("initial.checkpoint"), &digest)?;
        cs.rollover_managed(dir.join("managed.checkpoint"))?;
    }
    let store_dir = dir.join("store");
    let cs = std::sync::Arc::new(CheckpointStore::open_managed_with_deltas(&store_dir)?);
    let worker = CheckpointStore::start_delta_maintenance_worker(&cs)?;
    let (r0, w0) = io();
    let cpu0 = proc_cpu_ticks();
    let start = Instant::now();
    let mut client = Vec::new();
    let mut max_runs = 0;
    for s in (0..keys).step_by(1000) {
        let ks: Vec<_> = (s..(s + 1000).min(keys)).map(key).collect();
        let vs: Vec<_> = (s..(s + 1000).min(keys)).map(base_value).collect();
        let ops: Vec<_> = ks
            .iter()
            .zip(&vs)
            .map(|(k, v)| BatchOperation::Put { key: k, value: v })
            .collect();
        let t = Instant::now();
        let mut result = cs.write_batch(&ops);
        if result.is_ok() && every.is_some_and(|every| (s + 1000) % every == 0) {
            result = cs.publish_delta();
        }
        client.push(t.elapsed().as_nanos() as f64 / 1000.0);
        // A refused write ends the run: completing means none was refused.
        if let Err(error) = result {
            return Err(format!("write refused at {s}: {error}").into());
        }
        max_runs = max_runs.max(cs.delta_runs()?);
    }
    let seconds = start.elapsed().as_secs_f64();
    let status = worker.stop();
    report_worker(
        "grow-worker",
        keys,
        every,
        seconds,
        client,
        max_runs,
        &status,
        (r0, w0),
        cpu0,
    );
    let removed = cs.cleanup_delta_orphans()?;
    println!(
        "cleanup runs={} stages={}",
        removed.runs.len(),
        removed.stages.len()
    );
    Ok(())
}

/// Prefault the same timing buffer in every engine before the first sample.
/// Anonymous memory deltas include the allocator and any worker threads.
fn read_base(kind: &str, dir: &Path, keys: usize, stream: bool) -> R<()> {
    fn memory() -> R<serde_json::Value> {
        let file = "/proc/self/smaps_rollup";
        let rss = proc_field(file, "Rss:");
        let anon = proc_field(file, "Anonymous:");
        if rss == 0 || anon == 0 || anon > rss {
            return Err("missing or invalid smaps_rollup counters".into());
        }
        Ok(serde_json::json!({"rss_kib":rss, "anonymous_kib":anon}))
    }
    // The stream keeps drawing with replacement instead of replaying
    // the same key sequence. Report device counters separately from bytes.
    let reads = if stream { 60_000 } else { READS };
    let mut latency = vec![1.0_f64; reads];
    std::hint::black_box(&mut latency);
    let before = memory()?;
    let (r0, w0) = io();
    let t = Instant::now();
    let engine = Engine::open(kind, dir)?;
    let open_s = t.elapsed().as_secs_f64();
    let (r1, w1) = io();
    let opened = memory()?;
    let mut passes = Vec::new();
    let mut rng = Rng(0x5eed_0003);
    let phases = if stream {
        ["warmup", "continued"]
    } else {
        ["first", "repeat"]
    };
    for pass in phases {
        if !stream {
            rng = Rng(0x5eed_0003);
        }
        let device = || std::fs::read_to_string("/sys/fs/cgroup/io.stat");
        let device_before = if stream { Some(device()?) } else { None };
        let cpu = proc_cpu_ticks();
        let (r, w) = io();
        let start = Instant::now();
        for sample in &mut latency {
            let n = rng.next(keys);
            let k = key(n);
            let t = Instant::now();
            let got = engine.get(&k)?;
            *sample = t.elapsed().as_secs_f64() * 1e6;
            if got.as_deref() != Some(&[(n % 251) as u8; VALUE_BYTES][..]) {
                return Err(format!("missing or incorrect value for ordinal {n}").into());
            }
        }
        let elapsed = start.elapsed().as_secs_f64();
        let (end_r, end_w) = io();
        let cpu_ticks = proc_cpu_ticks() - cpu;
        let device_after = if stream { Some(device()?) } else { None };
        let mem = memory()?;
        latency.sort_unstable_by(f64::total_cmp);
        let mut result = serde_json::json!({
            "pass":pass, "memory":mem, "verified":reads,
            "elapsed_s":elapsed, "ops_s":reads as f64 / elapsed,
            "p50_us":latency[reads/2-1], "p99_us":latency[reads*99/100-1],
            "max_us": latency[reads-1], "cpu_ticks":cpu_ticks,
            "read_bytes":end_r-r, "write_bytes":end_w-w,
            "cache":engine.cache(),
        });
        if let (Some(before), Some(after)) = (device_before, device_after) {
            result["io_before"] = before.into();
            result["io_after"] = after.into();
        }
        passes.push(result);
    }
    println!(
        "{}",
        serde_json::json!({
            "engine":kind, "keys":keys, "before":before, "opened":opened,
            "open_s":open_s, "open_read_bytes":r1-r0, "open_write_bytes":w1-w0,
            "passes":passes, "peak_rss_mib":peak_mib(), "sqlite":rusqlite::version()
        })
    );
    Ok(())
}

fn read(kind: &str, dir: &Path, keys: usize) -> R<()> {
    let base_rss = rss_mib();
    let (r0, _) = io();
    let start = Instant::now();
    let engine = Engine::open(kind, dir)?;
    let open_s = start.elapsed().as_secs_f64();
    let open_rss = rss_mib();
    let (r_open, _) = io();
    let mut passes = Vec::new();
    for pass in ["after_cold_open", "evicted", "warm"] {
        if pass == "evicted" {
            evict(dir)?;
            // Also empty the engine's verified-block cache.
            let store = match &engine {
                Engine::Checkpoint(s) => Some(s),
                Engine::Economy(s, _) => Some(&**s),
                _ => None,
            };
            if let Some(s) = store {
                let limit = s.checkpoint_memory_status()?.block_cache.limit_bytes;
                s.set_checkpoint_block_cache_limit(0)?;
                s.set_checkpoint_block_cache_limit(limit)?;
            }
        }
        let (before, _) = io();
        let mut rng = Rng(0x5eed_0003);
        let mut d = Vec::with_capacity(READS);
        for _ in 0..READS {
            let n = rng.next(keys);
            let t = Instant::now();
            let v = engine.get(&key(n))?;
            d.push(t.elapsed().as_nanos() as f64 / 1000.0);
            // A key may have been rewritten or deleted by a write phase.
            if let Some(v) = v {
                if v.len() != VALUE_BYTES {
                    return Err("bad value length".into());
                }
            }
        }
        let (after, _) = io();
        passes.push(format!(
            "{pass}[{} disk_read_kib_per_get={:.1} {}]",
            summary(d),
            (after - before) as f64 / 1024.0 / READS as f64,
            engine.cache()
        ));
    }
    println!(
        "phase=read engine={kind} keys={keys} open_s={open_s:.3} open_disk_read_mib={:.1} rss_before_open_mib={base_rss:.1} rss_after_open_mib={open_rss:.1} rss_after_reads_mib={:.1} peak_mib={:.1} {}",
        (r_open - r0) as f64 / 1048576.0,
        rss_mib(),
        peak_mib(),
        passes.join(" ")
    );
    Ok(())
}

fn write(kind: &str, dir: &Path, keys: usize, name: &str) -> R<()> {
    let ops = workload(name, keys);
    let engine = Engine::open(kind, dir)?;
    let (r0, w0) = io();
    let start = Instant::now();
    let mut d = Vec::with_capacity(ops.len());
    let mut rollovers = 0;
    let mut last_overlay = engine.overlay_keys();
    let mut app_bytes = 0u64;
    for op in &ops {
        let t = Instant::now();
        match *op {
            Op::Put(n, version) => {
                engine.put(&key(n), &versioned_value(version))?;
                app_bytes += (16 + VALUE_BYTES) as u64;
            }
            Op::Delete(n) => {
                engine.delete(&key(n))?;
                app_bytes += 16;
            }
        }
        d.push(t.elapsed().as_nanos() as f64 / 1000.0);
        if let (Some(before), Some(now)) = (last_overlay, engine.overlay_keys()) {
            if now < before {
                rollovers += 1;
            }
            last_overlay = Some(now);
        }
    }
    let seconds = start.elapsed().as_secs_f64();
    let (r1, w1) = io();
    println!(
        "phase={name} engine={kind} keys={keys} ops={} seconds={seconds:.2} ops_per_s={:.0} {} rollovers={rollovers} app_mib={:.2} disk_write_mib={:.1} write_amp={:.1} disk_read_mib={:.1} rss_mib={:.1} peak_mib={:.1} {}",
        ops.len(),
        ops.len() as f64 / seconds,
        summary(d),
        app_bytes as f64 / 1048576.0,
        (w1 - w0) as f64 / 1048576.0,
        (w1 - w0) as f64 / app_bytes as f64,
        (r1 - r0) as f64 / 1048576.0,
        rss_mib(),
        peak_mib(),
        engine.cache()
    );
    Ok(())
}

fn scan(kind: &str, dir: &Path, keys: usize) -> R<()> {
    let engine = Engine::open(kind, dir)?;
    let (r0, _) = io();
    let start = Instant::now();
    let (total, digest) = engine.scan_all()?;
    let seconds = start.elapsed().as_secs_f64();
    let (r1, _) = io();
    println!(
        "phase=scan engine={kind} keys={keys} scanned={total} sha256={digest} seconds={seconds:.4} keys_per_s={:.0} disk_read_mib={:.1} rss_mib={:.1} peak_mib={:.1} {}",
        total as f64 / seconds,
        (r1 - r0) as f64 / 1048576.0,
        rss_mib(),
        peak_mib(),
        engine.cache()
    );
    Ok(())
}

fn verify(kind: &str, dir: &Path, keys: usize, after_writes: bool) -> R<()> {
    let workloads: &[&str] = if after_writes {
        &["write-same", "write-distinct"]
    } else {
        &[]
    };
    verify_with(kind, dir, keys, workloads)
}

fn verify_with(kind: &str, dir: &Path, keys: usize, workloads: &[&str]) -> R<()> {
    let mut model: HashMap<usize, Option<u64>> = HashMap::new();
    for &name in workloads {
        for op in workload(name, keys) {
            match op {
                Op::Put(n, v) => model.insert(n, Some(v)),
                Op::Delete(n) => model.insert(n, None),
            };
        }
    }
    let start = Instant::now();
    let engine = Engine::open(kind, dir)?;
    let open_s = start.elapsed().as_secs_f64();
    let open_rss = rss_mib();
    if let Engine::Checkpoint(cs) = &engine {
        if let Some(timings) = cs.delta_open_timings() {
            println!("open_timings {timings:?}");
        }
    }
    let (mut present, mut absent) = (0usize, 0usize);
    let extent = keys
        + if workloads.contains(&"maint") {
            MAINT_OPS / 2
        } else {
            0
        };
    for n in 0..extent {
        let got = engine.get(&key(n))?;
        let want = match model.get(&n) {
            Some(Some(v)) => Some(versioned_value(*v)),
            Some(None) => None,
            None if n < keys => Some(base_value(n)),
            None => None,
        };
        if got != want {
            return Err(format!("mismatch at key {n}").into());
        }
        if want.is_some() {
            present += 1;
        } else {
            absent += 1;
        }
    }
    println!(
        "phase=verify engine={kind} keys={keys} open_s={open_s:.3} rss_after_open_mib={open_rss:.1} verify_s={:.1} present={present} deleted={absent} rss_mib={:.1} peak_mib={:.1} result=exact",
        start.elapsed().as_secs_f64(),
        rss_mib(),
        peak_mib()
    );
    Ok(())
}

/// Reclaims an economy store into a compacted generation (inline values
/// when the engine is economy-inline), measuring the maintenance cost.
fn reclaim(kind: &str, dir: &Path) -> R<()> {
    let Engine::Economy(store, worker) = Engine::open(kind, dir)? else {
        return Err("reclaim needs an economy engine".into());
    };
    worker.stop();
    let store = std::sync::Arc::into_inner(store).ok_or("store still shared")?;
    let (r0, w0) = io();
    let start = Instant::now();
    let previous = dir.join("store.reclaim");
    let (store, report) = store
        .reclaim_delta(&previous, 0)
        .map_err(|(_, error)| error)?;
    let seconds = start.elapsed().as_secs_f64();
    let (r1, w1) = io();
    drop(store);
    println!(
        "phase=reclaim engine={kind} seconds={seconds:.2} old_bytes={} new_bytes={} live_keys={} disk_read_mib={:.1} disk_write_mib={:.1} rss_mib={:.1} peak_mib={:.1}",
        report.old_bytes,
        report.new_bytes,
        report.live_keys,
        (r1 - r0) as f64 / 1048576.0,
        (w1 - w0) as f64 / 1048576.0,
        rss_mib(),
        peak_mib()
    );
    Ok(())
}

/// Portable warm page-cache comparison. Check every returned value against
/// the pristine fixture and expose block hit counts alongside latency.
fn cache_read(dir: &Path, keys: usize) -> R<()> {
    let Engine::Economy(store, _worker) = open_economy(dir, false, false)? else {
        unreachable!()
    };
    for (phase, count) in [("warmup", keys), ("wide", keys), ("hot", 64)] {
        let mut rng = Rng(0x5eed_0003);
        let mut latency = Vec::with_capacity(READS);
        let before = store.checkpoint_memory_status()?.block_cache;
        let start = Instant::now();
        for _ in 0..READS {
            let n = rng.next(count);
            let k = key(n);
            let t = Instant::now();
            let got = store.get(&k)?;
            latency.push(t.elapsed().as_secs_f64() * 1e6);
            if got.as_deref() != Some(&[(n % 251) as u8; VALUE_BYTES][..]) {
                return Err(format!("incorrect value for {n}").into());
            }
        }
        let elapsed = start.elapsed().as_secs_f64();
        let after = store.checkpoint_memory_status()?.block_cache;
        latency.sort_unstable_by(f64::total_cmp);
        println!(
            "{}",
            serde_json::json!({
                "phase":phase,"reads":READS,"keys":keys,"active_keys":count,
                "hits":after.hits-before.hits,"misses":after.misses-before.misses,
                "cache_bytes":after.cached_bytes,"limit_bytes":after.limit_bytes,
                "reads_s":READS as f64 / elapsed,"p50_us":latency[READS/2-1],
                "p99_us":latency[READS*99/100-1]
            })
        );
    }
    Ok(())
}

fn main() -> R<()> {
    let a: Vec<String> = std::env::args().collect();
    if a.len() != 5 {
        return Err(
            "usage: economy_index_bench <store|checkpoint|economy|economy-inline|economy-point|sqlite> <dir> <keys> <phase>"
                .into(),
        );
    }
    let (kind, dir, keys) = (a[1].as_str(), Path::new(&a[2]), a[3].parse::<usize>()?);
    if keys < HOT_KEYS * 10 {
        return Err("too few keys".into());
    }
    match a[4].as_str() {
        "prepare" => prepare(kind, dir, keys),
        "grow" if kind == "checkpoint" => grow(dir, keys),
        "grow-delta" => grow_delta(dir, keys),
        "grow-worker" => grow_worker(dir, keys),
        "churn-worker" => churn_worker(dir, keys),
        "verify-churn" => verify_churn(dir, keys),
        "read" => read(kind, dir, keys),
        "cache-read" if kind == "economy" => cache_read(dir, keys),
        "read-base" => read_base(kind, dir, keys, false),
        "read-stream" => read_base(kind, dir, keys, true),
        name @ ("write-same" | "write-distinct" | "maint") => write(kind, dir, keys, name),
        "verify-maint" => verify_with(kind, dir, keys, &["maint"]),
        "verify" => verify(kind, dir, keys, true),
        "reclaim" => reclaim(kind, dir),
        "verify-grown" => verify(kind, dir, keys, false),
        "scan" => scan(kind, dir, keys),
        _ => Err("unknown phase".into()),
    }
}
