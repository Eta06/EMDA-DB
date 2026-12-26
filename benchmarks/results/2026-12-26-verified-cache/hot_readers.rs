use database_engine::CheckpointStore;
use std::error::Error;
use std::path::Path;
use std::sync::{Arc, Barrier};
use std::thread;
use std::time::Instant;

type Result<T> = std::result::Result<T, Box<dyn Error + Send + Sync>>;
const FIXTURE_KEYS: u64 = 500_000;
const KEY_MULTIPLIER: u64 = 0x9E37_79B9_7F4A_7C15;
const SAMPLE_STRIDE: usize = 127;

#[derive(Clone, Copy)]
struct Key {
    number: u64,
    bytes: [u8; 16],
    expected: [u8; 64],
}

fn working_set(count: usize) -> Vec<Key> {
    // Pick the key nearest the midpoint of each equal-width encoded prefix band.
    let band_width = u64::MAX / count as u64;
    let mut closest = vec![(u64::MAX, 0); count];
    for number in 0..FIXTURE_KEYS {
        let prefix = number.wrapping_mul(KEY_MULTIPLIER);
        let band = (prefix / band_width).min(count as u64 - 1);
        let distance = prefix.abs_diff(band * band_width + band_width / 2);
        if distance < closest[band as usize].0 {
            closest[band as usize] = (distance, number);
        }
    }
    closest
        .into_iter()
        .map(|(_, number)| {
            let mut bytes = [0; 16];
            bytes[..8].copy_from_slice(&number.wrapping_mul(KEY_MULTIPLIER).to_be_bytes());
            bytes[8..].copy_from_slice(&number.to_be_bytes());
            Key {
                number,
                bytes,
                expected: [(number % 251) as u8; 64],
            }
        })
        .collect()
}

fn shuffle(keys: &mut [Key], reader: usize) {
    let mut state = 0x5eed_0003_u64 + reader as u64;
    for end in (1..keys.len()).rev() {
        state ^= state << 13;
        state ^= state >> 7;
        state ^= state << 17;
        keys.swap(end, (state % (end as u64 + 1)) as usize);
    }
}

fn verify(key: &Key, value: Option<&[u8]>) -> Result<()> {
    if value != Some(key.expected.as_slice()) {
        return Err(format!("incorrect payload for fixture key {}", key.number).into());
    }
    Ok(())
}

struct Measurement {
    start: Instant,
    finish: Instant,
    latency_ns: Vec<u64>,
}

fn measure(
    store: &CheckpointStore,
    barrier: &Barrier,
    keys: &[Key],
    reader: usize,
    reads: usize,
) -> Result<Measurement> {
    let mut latency_ns = Vec::with_capacity(reads.div_ceil(SAMPLE_STRIDE));
    let mut next_sample = reader * 31;
    barrier.wait();
    let start = Instant::now();
    for (i, key) in keys.iter().cycle().take(reads).enumerate() {
        let value = if i == next_sample {
            let start_get = Instant::now();
            let value = store.get(&key.bytes);
            latency_ns.push(start_get.elapsed().as_nanos() as u64);
            next_sample += SAMPLE_STRIDE;
            value?
        } else {
            store.get(&key.bytes)?
        };
        verify(key, value.as_deref())?;
    }
    Ok(Measurement {
        start,
        finish: Instant::now(),
        latency_ns,
    })
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args_os().collect();
    if args.len() != 5 {
        return Err("usage: hot_readers FIXTURE READERS HOT_KEYS READS_PER_READER".into());
    }
    let fixture = Path::new(&args[1]);
    let readers: usize = args[2].to_string_lossy().parse()?;
    let hot_keys: usize = args[3].to_string_lossy().parse()?;
    let reads: usize = args[4].to_string_lossy().parse()?;
    if !matches!(readers, 1 | 4) || !matches!(hot_keys, 1 | 64 | 192) || reads < SAMPLE_STRIDE {
        return Err(
            "expected 1 or 4 readers, 1, 64 or 192 hot keys, and at least 127 reads per reader"
                .into(),
        );
    }
    let operations = readers.checked_mul(reads).ok_or("too many reads")?;
    let path = fixture.join("store").canonicalize()?;
    let store = Arc::new(CheckpointStore::open_managed_with_deltas(path)?);
    store.set_delta_quota(Some(4 << 30))?;
    store.set_delta_group_commit(true)?;
    store.set_delta_reclaim_reserve(true)?;
    store.set_delta_reclaim_reserve_options(true, true)?;
    store.set_delta_inline_values(false)?;
    if let Some(limit) = std::env::var("EMDA_BENCH_BLOCK_CACHE_BYTES")
        .ok()
        .and_then(|value| value.parse().ok())
    {
        store.set_checkpoint_block_cache_limit(limit)?;
    }
    if store.overlay_keys()? != 0 || store.delta_runs()? != 0 {
        return Err("expected a pristine checkpoint with no overlay or delta runs".into());
    }
    let _worker = CheckpointStore::start_delta_maintenance_worker(&store)?;

    let keys = working_set(hot_keys);
    for key in &keys {
        verify(key, store.get(&key.bytes)?.as_deref())?;
    }
    let warmed = store.checkpoint_memory_status()?.block_cache;
    for key in &keys {
        verify(key, store.get(&key.bytes)?.as_deref())?;
    }
    let before = store.checkpoint_memory_status()?;
    if before.block_cache.hits.checked_sub(warmed.hits) != Some(hot_keys as u64)
        || before.block_cache.misses != warmed.misses
    {
        return Err(format!(
            "working set did not stay cached: warmed={warmed:?} before={:?}",
            before.block_cache
        )
        .into());
    }

    let barrier = Barrier::new(readers);
    let measurements = thread::scope(|scope| -> Result<Vec<Measurement>> {
        let mut handles = Vec::with_capacity(readers);
        for reader in 0..readers {
            let mut order = keys.clone();
            shuffle(&mut order, reader);
            let (store, barrier) = (&*store, &barrier);
            handles.push(scope.spawn(move || measure(store, barrier, &order, reader, reads)));
        }
        handles
            .into_iter()
            .map(|handle| handle.join().map_err(|_| "reader panicked")?)
            .collect()
    })?;
    let after = store.checkpoint_memory_status()?.block_cache;
    let hits = after
        .hits
        .checked_sub(before.block_cache.hits)
        .ok_or("cache hit counter decreased")?;
    let misses = after
        .misses
        .checked_sub(before.block_cache.misses)
        .ok_or("cache miss counter decreased")?;
    if hits != operations as u64 || misses != 0 {
        return Err(format!("timed cache counts: expected {operations} hits and 0 misses, got {hits} hits and {misses} misses").into());
    }

    let start = measurements.iter().map(|m| m.start).min().unwrap();
    let finish = measurements.iter().map(|m| m.finish).max().unwrap();
    let seconds = (finish - start).as_secs_f64();
    let mut latency: Vec<_> = measurements
        .into_iter()
        .flat_map(|m| m.latency_ns)
        .collect();
    latency.sort_unstable();
    let percentile = |p: usize| latency[(latency.len() * p).div_ceil(100) - 1] as f64 / 1_000.0;
    println!(
        "rlib={:?} rlib_sha256={} readers={readers} hot_keys={hot_keys} reads_per_reader={reads} reads={operations} elapsed_s={seconds:.9} reads_s={:.0} samples={} sample_stride={SAMPLE_STRIDE} p50_us={:.3} p99_us={:.3} hits={hits} misses={misses} cached_blocks={} cache_bytes={} cache_limit_bytes={} block_bytes={}",
        option_env!("HOT_READERS_RLIB").unwrap_or("unrecorded"),
        option_env!("HOT_READERS_RLIB_SHA256").unwrap_or("unrecorded"),
        operations as f64 / seconds,
        latency.len(),
        percentile(50),
        percentile(99),
        after.cached_blocks,
        after.cached_bytes,
        after.limit_bytes,
        before.effective_block_bytes,
    );
    Ok(())
}
