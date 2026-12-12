use std::hint::black_box;
use std::time::Instant;

fn main() {
    println!("bytes,pair,repetitions,old_ns,new_ns");
    for size in [0, 8, 16, 32, 64, 1024, 16384, 131072usize] {
        let bytes: Vec<_> = (0..size).map(|i| (i * 173) as u8).collect();
        assert_eq!(old(&bytes), hex(&bytes));
        let reps = 16_777_216 / size.max(16);
        for pair in 0..=8 {
            let mut elapsed = [0; 2];
            for turn in 0..2 {
                let k = (turn + pair) % 2;
                let encode = [old, hex][k];
                let start = Instant::now();
                for _ in 0..reps {
                    black_box(encode(black_box(&bytes)));
                }
                elapsed[k] = start.elapsed().as_nanos();
            }
            if pair != 0 {
                println!("{size},{pair},{reps},{},{}", elapsed[0], elapsed[1]);
            }
        }
    }
}
