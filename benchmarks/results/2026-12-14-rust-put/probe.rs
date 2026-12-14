pub fn run_frame_probe() {
    let client = Client::new(
        ClientOptions {
            address: "127.0.0.1:1".parse().unwrap(),
            server_name: "localhost".into(),
            project: "app".into(),
            credential: "writer".into(),
            token: "00".repeat(32),
            timeout: Duration::from_secs(1),
        },
        RootCertStore::empty(),
    )
    .unwrap();
    for (width, size) in [
        (0, 64),
        (0, 1024),
        (0, 65536),
        (1, 64),
        (16, 64),
        (64, 64),
        (16, 4096),
        (64, 1024),
        (1, 130000),
    ] {
        let value: Vec<u8> = (0..=255).cycle().take(size).collect();
        let keys: Vec<_> = (0..width.max(1)).map(|i| format!("app/é/{i}")).collect();
        let entries: Vec<_> = keys
            .iter()
            .map(|k| (k.as_str(), value.as_slice()))
            .collect();
        let encode = || {
            let input = std::hint::black_box(&entries);
            if width == 0 {
                client
                    .encode_request(&Operation::kv_put(input[0].0, input[0].1).unwrap(), None)
                    .unwrap()
            } else {
                client
                    .encode_request(&put_many_operation(input).unwrap(), None)
                    .unwrap()
            }
        };
        let frame = encode();
        let count = (32_000_000 / frame.len()).clamp(256, 100000);
        let start = Instant::now();
        for _ in 0..count {
            std::hint::black_box(encode());
        }
        let ns = start.elapsed().as_nanos() / count as u128;
        println!(
            "{width} {size} {} {count} {:x} {ns}",
            frame.len(),
            Sha256::digest(&frame)
        );
    }
}
