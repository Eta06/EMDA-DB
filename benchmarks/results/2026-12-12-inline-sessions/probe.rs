// Appended only to src/checkpoint_store/tests/inline_values.rs in temporary archives.
#[test]
fn compare_inline_session_reads() {
    const N: usize = 512;
    const READS: usize = N * 512;
    let keys: Vec<_> = (0..N).map(|n| key(n as u32)).collect();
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
        for start in [0, N / 2] {
            let ops: Vec<_> = (start..start + N / 2)
                .map(|n| BatchOperation::Put {
                    key: &keys[n],
                    value: &values[n],
                })
                .collect();
            store.write_batch(&ops).unwrap();
            store.publish_delta().unwrap();
        }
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
                for count in [N * 16, READS] {
                    let mut admitted = 0;
                    let start = std::time::Instant::now();
                    for step in 0..count {
                        let n = (step * 173) % N;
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
                        println!("PROBE,{inline},{},{count},{elapsed}", $kind);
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
