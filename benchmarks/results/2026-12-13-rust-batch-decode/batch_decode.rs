//! Session read probe for the private test fixture.
use database_engine::remote::{Client, ClientOptions};
use serde_json::Value;
use std::net::Ipv4Addr;
use std::path::Path;
use std::time::Duration;

fn main() {
    let input: Value = serde_json::from_reader(std::io::stdin().lock()).unwrap();
    let port = u16::try_from(input["port"].as_u64().unwrap()).unwrap();
    let client = Client::with_ca_pem(
        ClientOptions {
            address: (Ipv4Addr::LOCALHOST, port).into(),
            server_name: "localhost".into(),
            project: input["project"].as_str().unwrap().into(),
            credential: "reader".into(),
            token: input["token"].as_str().unwrap().into(),
            timeout: Duration::from_secs(5),
        },
        Path::new(input["ca"].as_str().unwrap()),
    )
    .unwrap();
    let mut session = client.open_session().unwrap();
    for (size, count, calls) in [
        (64, 1, 2000),
        (64, 64, 1000),
        (1984, 64, 400),
        (32512, 4, 400),
    ] {
        let keys: Vec<_> = (0..count).map(|n| format!("k/{size}/{n}")).collect();
        let refs: Vec<_> = keys.iter().map(String::as_str).collect();
        let expected: Vec<_> = (0..count)
            .map(|n| Some((0..size).map(|i| (i + n) as u8).collect::<Vec<_>>()))
            .collect();
        let mut samples = Vec::with_capacity(calls);
        for i in 0..calls + 32 {
            let start = std::time::Instant::now();
            let values = session.kv_get_many(&refs).unwrap();
            let ns = start.elapsed().as_nanos();
            assert_eq!(values, expected);
            if i >= 32 {
                samples.push(ns);
            }
        }
        samples.sort_unstable();
        println!(
            "{} {} {} {} {} {}",
            size,
            count,
            calls,
            samples.iter().sum::<u128>() / calls as u128,
            samples[calls / 2 - 1],
            samples[calls * 99 / 100 - 1]
        );
    }
}
