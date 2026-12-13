use database_engine::{CheckpointStore, Store};
use std::{hint::black_box, time::Instant};

fn main() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("store");
    let cp = temp.path().join("base");
    let data: Vec<_> = (0..64u8).map(|n| vec![n; 1984]).collect();
    let keys: Vec<_> = (0..64u8).map(|n| format!("bulk/{n:03}")).collect();
    let s = Store::open(&path).unwrap();
    for (k, v) in keys.iter().zip(&data) {
        s.put(k.as_bytes(), v).unwrap();
    }
    let digest = s.checkpoint_to(&cp).unwrap();
    drop(s);
    macro_rules! run {
        ($store:expr,$label:literal) => {{
            let store = $store;
            for distinct in [64, 16, 1] {
                let refs: Vec<_> = (0..64).map(|i| keys[i % distinct].as_bytes()).collect();
                let expected: Vec<_> = (0..64).map(|i| Some(data[i % distinct].clone())).collect();
                let get = || store.get_many_bounded(&refs, 127 * 1024).unwrap();
                assert_eq!(get(), expected);
                for _ in 0..128 {
                    black_box(get());
                }
                let start = Instant::now();
                for _ in 0..10000 {
                    black_box(get());
                }
                let ns = start.elapsed().as_nanos() / 10000;
                assert_eq!(get(), expected);
                println!("{} {distinct} {ns}", $label);
            }
        }};
    }
    run!(Store::open(&path).unwrap(), "ordinary");
    run!(
        CheckpointStore::open(&path, &cp, &digest).unwrap(),
        "checkpoint"
    );
}
