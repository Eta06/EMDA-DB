#[test]
fn compare_readback_probe() {
    use std::sync::Arc;
    use std::time::Instant;
    let dir = tempfile::tempdir().unwrap();
    for (count, width) in [(1024, 9), (16384, 9), (4096, 256)] {
        let model: Model = (0..count)
            .map(|i| {
                let mut key = format!("Kk{i:07}").into_bytes();
                key.resize(width, b'x');
                let value = (i % 4 != 0).then(|| ValueLocation::new(1000 + i * 10, 8, i as u32));
                (key, value)
            })
            .collect();
        let expected: BTreeMap<Arc<[u8]>, _> = model
            .iter()
            .map(|(k, v)| (Arc::from(k.as_slice()), *v))
            .collect();
        let (path, written) = write(
            dir.path(),
            &format!("run-{count}"),
            header(1000, 1_000_000),
            &model,
        );
        let mut reference = None;
        for pair in 0..18 {
            for borrowed in [pair % 2 != 0, pair % 2 == 0] {
                let run = BlockRun::open(&path, written, LIMITS).unwrap();
                assert_eq!(run.filter_bytes(), 0);
                let start = Instant::now();
                if borrowed {
                    assert!(
                        run.matches_entries(expected.iter().map(|(k, v)| (k.as_ref(), *v)))
                            .unwrap()
                    );
                } else {
                    let mut want = expected.iter();
                    for entry in run.stream() {
                        let (k, v) = entry.unwrap();
                        match want.next() {
                            Some((key, value)) if key[..] == k[..] && *value == v => {}
                            _ => panic!("mismatch"),
                        }
                    }
                    assert!(want.next().is_none());
                }
                let ns = start.elapsed().as_nanos();
                let bits = &run.filter.get().unwrap().bits;
                assert_eq!(reference.get_or_insert_with(|| bits.clone()), bits);
                if pair >= 2 {
                    println!("sample {count} {width} {pair} {borrowed} {ns}");
                }
            }
        }
    }
}
