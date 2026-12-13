use database_engine::CheckpointStore;
use std::time::Instant;
fn main() -> std::io::Result<()> {
    let mut args = std::env::args().skip(1);
    let dir = args.next().unwrap();
    let setup = args.next().unwrap() == "setup";
    let s = CheckpointStore::open_managed_with_delta_point_reads(&dir)?;
    s.set_delta_quota(Some(4 << 30))?;
    s.set_delta_reclaim_reserve(true)?;
    s.set_delta_reclaim_reserve_options(true, true)?;
    s.set_delta_inline_values(true)?;
    s.set_checkpoint_block_cache_limit(0)?;
    if setup {
        for i in 0..16384 {
            let k = key(80000+i);
            if i % 5 == 0 { s.delete(&k)?; } else { s.put(&k, &[i as u8;64])?; }
        }
    } else {
        let t = Instant::now();
        s.publish_delta()?;
        println!("{}", t.elapsed().as_micros());
        drop(s);
        let s = CheckpointStore::open_managed_with_delta_point_reads(&dir)?;
        for i in 0..16384 {
            let v = s.get(&key(80000+i))?;
            assert_eq!(v, (i%5 != 0).then(|| vec![i as u8;64]));
        }
    }
    Ok(())
}
fn key(n: usize) -> [u8; 16] {
    let mut k = [0; 16];
    k[..8].copy_from_slice(&(n as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15).to_be_bytes());
    k[8..].copy_from_slice(&(n as u64).to_be_bytes());
    k
}
