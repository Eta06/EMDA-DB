use sha2::{Digest, Sha256};
use std::{hint::black_box as bb, time::Instant};
fn main() {
    for n in [
        512, 1024, 2048, 4095, 4096, 4097, 5119, 8191, 8192, 16383, 32767, 60013, 65535,
    ] {
        let data = vec![26u8; n + 26];
        for trial in 0..6 {
            for j in 0..4 {
                let mode = if trial % 2 == 0 { j } else { 3 - j };
                let start = Instant::now();
                for _ in 0..67108864 / n {
                    let b = bb(&data[..]);
                    match mode {
                        0 => {
                            bb(crc32fast::hash(b));
                            bb(crc32fast::hash(&b[26..]));
                        }
                        1 => {
                            let mut h = crc32fast::Hasher::new();
                            h.update(&b[..26]);
                            let mut v = crc32fast::Hasher::new();
                            v.update(&b[26..]);
                            h.combine(&v);
                            bb((h.finalize(), v.finalize()));
                        }
                        2 => {
                            bb(Sha256::digest(b));
                        }
                        _ => {
                            bb(crc32fast::hash(b));
                        }
                    }
                }
                println!("{n} {trial} {mode} {}", start.elapsed().as_micros());
            }
        }
    }
}
