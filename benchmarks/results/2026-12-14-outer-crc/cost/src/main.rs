use crc32fast::Hasher;
use std::hint::black_box;
use std::time::Instant;

fn run(bytes: &[u8], len: usize, reuse: bool) -> (u32, u32) {
    let mut outer = Hasher::new();
    if !reuse {
        outer.update(bytes);
    }
    let mut result = 0;
    for record in bytes.chunks_exact(len + 30) {
        let mut child = Hasher::new();
        child.update(&record[..26]);
        let mut tail = Hasher::new();
        tail.update(&record[26..26 + len]);
        child.combine(&tail);
        if reuse {
            outer.update(&record[..26]);
            outer.combine(&tail);
            outer.update(&record[26 + len..]);
        }
        result ^= black_box(child.finalize()) ^ black_box(tail.finalize());
    }
    (outer.finalize(), result)
}
fn main() {
    for len in [4096usize, 8192, 16384, 65536] {
        let n = (64 << 20) / (len + 30);
        let bytes: Vec<_> = (0..n * (len + 30)).map(|i| (i ^ (i >> 15)) as u8).collect();
        let expected = run(&bytes, len, false);
        for i in 0..14 {
            for reuse in [i % 2 == 0, i % 2 != 0] {
                let start = Instant::now();
                let r = run(black_box(&bytes), len, reuse);
                let ns = start.elapsed().as_nanos();
                assert_eq!(r, expected);
                if i >= 2 {
                    println!("{len} {i} {reuse} {ns}");
                }
            }
        }
    }
}
