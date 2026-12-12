//! Copy into examples/ in a scratch source export. Prepare without a RAM cap
//! once, then scan the same absolute path in each measured process.
//! probe prepare PATH N   (PATH must not exist)
//! probe scan PATH N
use database_engine::{BatchOperation, CheckpointStore, Store};
use sha2::{Digest, Sha256};
use std::{fs, path::Path, time::Instant};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn key(n: u64) -> [u8; 16] {
    (n as u128).to_be_bytes()
}

fn value(n: u64) -> [u8; 64] {
    let mut v = [0xa5; 64];
    v[..8].copy_from_slice(&n.to_le_bytes());
    v
}

fn prepare(dir: &Path, n: u64) -> Result<()> {
    fs::create_dir(dir)?;
    // Fisher-Yates driven by SplitMix64. Keep the last insertion for the
    // delta that triggers the inline fold. No compact or log replacement.
    let mut order: Vec<_> = (0..n).collect();
    let mut seed = 0x5eed_u64;
    for i in (1..n).rev() {
        seed = seed.wrapping_add(0x9e3779b97f4a7c15);
        let mut z = seed;
        z = (z ^ (z >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94d049bb133111eb);
        order.swap(i as usize, ((z ^ (z >> 31)) % (i + 1)) as usize);
    }
    assert!(order.windows(2).any(|p| p[0] > p[1]));
    let last = order.pop().unwrap();
    let path = dir.join("store");
    let initial = dir.join("initial.checkpoint");
    let store = Store::open(&path)?;
    for batch in order.chunks(1000) {
        let rows: Vec<_> = batch.iter().map(|&j| (key(j), value(j))).collect();
        let ops: Vec<_> = rows
            .iter()
            .map(|(key, value)| BatchOperation::Put { key, value })
            .collect();
        store.write_batch(&ops)?;
    }
    let digest = store.checkpoint_to(&initial)?;
    drop(store);
    CheckpointStore::open(&path, &initial, &digest)?
        .rollover_managed(dir.join("managed.checkpoint"))?;
    let store = CheckpointStore::open_managed_with_deltas(&path)?;
    store.set_delta_quota(Some(4 << 30))?;
    store.set_delta_reclaim_reserve(true)?;
    store.set_delta_reclaim_reserve_options(true, true)?;
    store.set_delta_inline_values(true)?;
    store.put(&key(last), &value(last))?;
    store.publish_delta()?;
    store.fold_deltas_into_base()?;
    assert_eq!(store.delta_runs()?, 0);
    assert_eq!(store.overlay_keys()?, 0);
    assert_eq!(store.audit_delta_inline_values()?, n);
    println!(r#"{{"audited_inline":{n}}}"#);
    Ok(())
}

#[cfg(target_os = "linux")]
fn reads() -> Result<u64> {
    let io = fs::read_to_string("/proc/self/io")?;
    Ok(io
        .lines()
        .find_map(|l| l.strip_prefix("read_bytes:"))
        .ok_or("missing read_bytes")?
        .trim()
        .parse()?)
}
#[cfg(not(target_os = "linux"))]
fn reads() -> Result<u64> {
    Ok(0)
}

fn scan(dir: &Path, n: u64) -> Result<()> {
    let r0 = reads()?;
    let start = Instant::now();
    let store = CheckpointStore::open_managed_with_deltas(dir.join("store"))?;
    let open_s = start.elapsed().as_secs_f64();
    assert_eq!(store.delta_runs()?, 0);
    assert_eq!(store.overlay_keys()?, 0);
    let mut after: Option<Vec<u8>> = None;
    let mut i = 0;
    let mut sha = Sha256::new();
    let r1 = reads()?;
    let start = Instant::now();
    loop {
        let page = store.scan(after.as_deref(), None, 1024)?;
        if page.is_empty() {
            break;
        }
        for (k, v) in &page {
            assert_eq!(k.as_slice(), key(i));
            assert_eq!(v.as_slice(), value(i));
            sha.update(k);
            sha.update(v);
            i += 1;
        }
        after = page.last().map(|(k, _)| k.clone());
    }
    let scan_s = start.elapsed().as_secs_f64();
    let r2 = reads()?;
    assert_eq!(i, n);
    println!(
        r#"{{"scanned":{i},"sha256":"{:x}","open_s":{open_s:.6},"scan_s":{scan_s:.6},"open_read_bytes":{},"scan_read_bytes":{}}}"#,
        sha.finalize(),
        r1 - r0,
        r2 - r1
    );
    Ok(())
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().collect();
    let [_, mode, dir, count] = args.as_slice() else {
        return Err("usage: probe prepare|scan PATH N".into());
    };
    let n = count.parse()?;
    if !(16..=1_000_000).contains(&n) {
        return Err("N must be 16..=1000000".into());
    }
    match mode.as_str() {
        "prepare" => prepare(Path::new(dir), n),
        "scan" => scan(Path::new(dir), n),
        _ => Err("unknown mode".into()),
    }
}
