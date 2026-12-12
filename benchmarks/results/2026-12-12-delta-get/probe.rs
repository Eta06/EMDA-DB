//! Run prepare once, then run read on the same disposable managed store.
use database_engine::{BatchOperation, CheckpointStore, Store};
use std::{path::Path, time::Instant};
const KEYS: u64 = 16000;

fn key(i: u64) -> [u8; 16] {
    (i as u128).to_be_bytes()
}
fn value(i: u64) -> [u8; 64] {
    let mut v = [0xa5; 64];
    v[..8].copy_from_slice(&i.to_le_bytes());
    v
}
fn main() -> std::io::Result<()> {
    let args = std::env::args().collect::<Vec<_>>();
    let path = Path::new(&args[2]);
    let store = path.join("store");
    if args[1] == "prepare" {
        std::fs::create_dir(path)?;
        let base = path.join("initial");
        let empty = Store::open(&store)?;
        let sha = empty.checkpoint_to(&base)?;
        drop(empty);
        CheckpointStore::open(&store, base, &sha)?
            .rollover_managed(path.join("managed.checkpoint"))?;
        let db = CheckpointStore::open_managed_with_deltas(&store)?;
        for start in (0..KEYS).step_by(1000) {
            let rows: Vec<_> = (start..start + 1000).map(|i| (key(i), value(i))).collect();
            let batch: Vec<_> = rows
                .iter()
                .map(|(key, value)| BatchOperation::Put { key, value })
                .collect();
            db.write_batch(&batch)?;
        }
        db.publish_delta()?;
        return Ok(());
    }
    assert_eq!(args[1], "read");
    let db = CheckpointStore::open_managed_with_deltas(&store)?;
    assert_eq!(db.delta_runs()?, 1);
    assert_eq!(db.overlay_keys()?, 0);
    for i in 0..KEYS {
        assert_eq!(db.get(&key(i))?.as_deref(), Some(&value(i)[..]));
    }
    let mut random = 0x5eed_u64;
    let count = 100_000;
    let mut times = Vec::with_capacity(count);
    let t = Instant::now();
    for _ in 0..count {
        random ^= random << 13;
        random ^= random >> 7;
        random ^= random << 17;
        let n = random % KEYS;
        let k = key(n);
        let start = Instant::now();
        let got = db.get(&k)?;
        times.push(start.elapsed().as_nanos());
        assert_eq!(got.as_deref(), Some(&value(n)[..]));
    }
    let elapsed = t.elapsed().as_secs_f64();
    times.sort_unstable();
    println!(
        "verified={count} ops_s={:.0} p50_ns={} p99_ns={} max_ns={}",
        count as f64 / elapsed,
        times[count / 2 - 1],
        times[count * 99 / 100 - 1],
        times[count - 1]
    );
    Ok(())
}
