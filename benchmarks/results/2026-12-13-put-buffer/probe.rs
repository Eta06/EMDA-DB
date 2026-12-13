// Each arm starts with an owned String, as in a parsed request.
mod base;
mod wire_hex;
include!("put.rs");

use std::{hint::black_box, time::Instant};

fn main() {
    let arms: [fn(String) -> Option<Vec<u8>>; 3] = [
        |s| base::from_hex(&s),
        |s| wire_hex::from_hex(&s),
        decode_put,
    ];
    for n in [16, 64, 256, 511, 512, 513, 1024, 4096, 16384, 65536, 130000] {
        let want: Vec<_> = (0..n).map(|i| (i * 173 + 47) as u8).collect();
        let text: String = want.iter().map(|v| format!("{v:02x}")).collect();
        let count = (8 * 1024 * 1024 / n).min(100000);
        for round in 0..12 {
            for i in 0..3 {
                let arm = (i + round) % 3;
                let run = arms[arm];
                assert_eq!(run(text.clone()).unwrap(), want);
                let start = Instant::now();
                for _ in 0..count {
                    black_box(run(black_box(text.clone())).unwrap());
                }
                println!("{n} {round} {arm} {count} {}", start.elapsed().as_nanos());
            }
        }
    }
}
