#[cfg(test)]
mod decode_bench {
    use super::*;
    use std::{hint::black_box, time::Instant};

    #[test]
    fn measure() {
        let arms: [fn(String) -> Option<Vec<u8>>; 2] = [old::decode_put, decode_put];
        for size in [64, 4096] {
            let value: Vec<_> = (0..size).map(|i| (i * 173 + 47) as u8).collect();
            let fields: Vec<_> = (0..16)
                .map(|i| format!(r#"{{"key":"key{i}","value_hex":"{}"}}"#, hex(&value)))
                .collect();
            let body = format!(
                r#"{{"version":1,"project":"app","credential":"admin","token":"{}","operation":{{"op":"kv_put_many","entries":[{}]}}}}"#,
                "ab".repeat(32),
                fields.join(",")
            );
            let count = if size == 64 { 5000 } else { 500 };
            for run in 0..12 {
                for phase in [0, 1, 2, 3] {
                    if phase == 3 && run % 2 == 1 {
                        continue;
                    }
                    let arm = if phase == 3 { 0 } else { (phase + run) % 2 };
                    let decode = arms[arm];
                    let text = hex(&value);
                    assert_eq!(decode(text.clone()).unwrap(), value);
                    let start = Instant::now();
                    for _ in 0..count {
                        if phase == 2 {
                            for _ in 0..16 {
                                black_box(decode(black_box(text.clone())).unwrap());
                            }
                            continue;
                        }
                        let req = parse_request(black_box(body.as_bytes())).ok().unwrap();
                        if phase == 3 {
                            black_box(req);
                            continue;
                        }
                        let Operation::KvPutMany { entries } = req.operation else {
                            panic!()
                        };
                        assert_eq!(entries.len(), 16);
                        for e in entries {
                            black_box(decode(e.value_hex).unwrap());
                        }
                    }
                    println!(
                        "\nBENCH {size} {run} {phase} {arm} {count} {}",
                        start.elapsed().as_nanos()
                    );
                }
            }
        }
    }
}
