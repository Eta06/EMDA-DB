// Standalone allocator diagnostic. Build this separately from the timed probes.
use database_engine::CheckpointStore;
use std::alloc::{GlobalAlloc, Layout, System};
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};

struct Counter;
static CALLS: AtomicUsize = AtomicUsize::new(0);
static BYTES: AtomicUsize = AtomicUsize::new(0);
static LIVE: AtomicUsize = AtomicUsize::new(0);

// SAFETY: forward every allocation and deallocation unchanged to System.
// The counters use only nonallocating atomics. The default realloc path
// counts a new request followed by a deallocation.
unsafe impl GlobalAlloc for Counter {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        let p = unsafe { System.alloc(layout) };
        if !p.is_null() {
            CALLS.fetch_add(1, Relaxed);
            BYTES.fetch_add(layout.size(), Relaxed);
            LIVE.fetch_add(layout.size(), Relaxed);
        }
        p
    }
    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        LIVE.fetch_sub(layout.size(), Relaxed);
        unsafe { System.dealloc(ptr, layout) };
    }
}

#[global_allocator]
static GLOBAL: Counter = Counter;

fn get(store: &CheckpointStore, number: usize) -> std::io::Result<()> {
    let mut key = [0u8; 16];
    let prefix = (number as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15);
    key[..8].copy_from_slice(&prefix.to_be_bytes());
    key[8..].copy_from_slice(&(number as u64).to_be_bytes());
    assert_eq!(
        store.get(&key)?.as_deref(),
        Some(&[(number % 251) as u8; 64][..])
    );
    Ok(())
}

fn main() -> std::io::Result<()> {
    let fixture = std::path::PathBuf::from(std::env::args_os().nth(1).unwrap());
    let width: usize = std::env::args().nth(2).unwrap().parse().unwrap();
    assert!([1, 64, 192].contains(&width));
    let path = fixture.join("store").canonicalize()?;
    let before_open = LIVE.load(Relaxed);
    let store = CheckpointStore::open_managed_with_deltas(&path)?;
    let initial = store.checkpoint_memory_status()?.block_cache;
    assert_eq!(initial.cached_blocks, 0);
    let empty_bytes = LIVE.load(Relaxed);
    let opened = empty_bytes - before_open;
    for n in 0..width {
        get(&store, n)?;
    }
    let warm = store.checkpoint_memory_status()?.block_cache;
    let before = (LIVE.load(Relaxed), CALLS.load(Relaxed), BYTES.load(Relaxed));
    const READS: usize = 120_000;
    for n in (0..width).cycle().take(READS) {
        get(&store, n)?;
    }
    let calls = CALLS.load(Relaxed) - before.1;
    let requested = BYTES.load(Relaxed) - before.2;
    let retained = LIVE.load(Relaxed) - empty_bytes;
    let after = store.checkpoint_memory_status()?.block_cache;
    assert_eq!(after.hits - warm.hits, READS as u64);
    assert_eq!(after.misses, warm.misses);
    assert_eq!(after.cached_blocks, width);
    println!(
        "keys={width} reads={READS} open_bytes={opened} alloc_calls={calls} requested_bytes={requested} retained_bytes={retained} payload_bytes={} over_payload_bytes={}",
        after.cached_bytes,
        retained - after.cached_bytes
    );
    Ok(())
}
