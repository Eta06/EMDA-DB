// Appended only to src/checkpoint_store/tests/inline_values.rs in temporary archives.
#[test]
fn compare_inline_session_reads() {
    const N: usize = 2048;
    const READS: usize = N * 128;
    for case in ["prefix", "counter", "scatter", "shared", "short", "skew"] {
        let keys: Vec<_> = (0..N)
            .map(|n| {
                let z = (n as u64).wrapping_mul(0x9E3779B97F4A7C15);
                match case {
                    "prefix" => format!("K{z:016x}").into_bytes(),
                    "counter" => format!("K{n:016x}").into_bytes(),
                    "scatter" => [z.to_be_bytes(), (n as u64).to_be_bytes()].concat(),
                    "shared" => [vec![97; 32], (n as u64).to_be_bytes().to_vec()].concat(),
                    "short" => (n as u32).to_be_bytes().to_vec(),
                    _ => [
                        if n % 16 == 0 { z } else { 0 }.to_be_bytes(),
                        (n as u64).to_be_bytes(),
                    ]
                    .concat(),
                }
            })
            .collect();
        let values: Vec<_> = (0..N)
            .map(|n| {
                let mut v = [n as u8; 64];
                v[..4].copy_from_slice(&(n as u32).to_le_bytes());
                v
            })
            .collect();
        for inline in [true, false] {
            let (_dir, path) = delta_fixture();
            let store = open(&path, inline);
            for start in (0..N).step_by(256) {
                let ops: Vec<_> = (start..start + 256)
                    .map(|n| BatchOperation::Put {
                        key: &keys[n],
                        value: &values[n],
                    })
                    .collect();
                store.write_batch(&ops).unwrap();
            }
            store.publish_delta().unwrap();
            store.fold_deltas_into_base().unwrap();
            assert_eq!(store.delta_runs().unwrap(), 0);
            let expected = if inline { b"EMDAIDX2" } else { b"EMDAIDX1" };
            assert_eq!(magic(&base_path(&store)), expected);
            assert_eq!(
                store.audit_delta_inline_values().unwrap(),
                if inline { N as u64 + 1 } else { 0 }
            );

            macro_rules! measure {
                ($session:expr, $kind:literal) => {{
                    for count in [N * 4, READS] {
                        let mut admitted = 0;
                        let start = std::time::Instant::now();
                        for step in 0..count {
                            let n = ((step as u64).wrapping_mul(0xd1342543de82ef95) >> 53) as usize;
                            let got = $session.get_admitted_with_peek(
                                &keys[n],
                                |len| {
                                    assert_eq!(len, 64);
                                    admitted += 1;
                                    Ok(())
                                },
                                |_| {},
                            )?;
                            assert_eq!(got.as_deref(), Some(&values[n][..]));
                        }
                        let elapsed = start.elapsed().as_nanos();
                        assert_eq!(admitted, count);
                        if count == READS {
                            println!("PROBE,{case},{inline},{},{count},{elapsed}", $kind);
                        }
                    }
                    Ok(())
                }};
            }
            store
                .snapshot()
                .unwrap()
                .with_point_session(|points| measure!(points, "snapshot"))
                .unwrap();
            store
                .transaction_with_read_set(|tx| {
                    tx.with_point_session(|points| measure!(points, "transaction"))
                })
                .unwrap();
        }
    }
}
