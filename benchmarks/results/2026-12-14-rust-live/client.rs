use database_engine::remote::{Client, ClientOptions, Operation};
use serde_json::Value;
use std::{
    net::Ipv4Addr,
    path::Path,
    time::{Duration, Instant},
};

fn main() {
    let input: Value = serde_json::from_reader(std::io::stdin().lock()).unwrap();
    let client = Client::with_ca_pem(
        ClientOptions {
            address: (
                Ipv4Addr::LOCALHOST,
                u16::try_from(input["port"].as_u64().unwrap()).unwrap(),
            )
                .into(),
            server_name: "localhost".into(),
            project: input["profile"].as_str().unwrap().into(),
            credential: "operator".into(),
            token: input["token"].as_str().unwrap().into(),
            timeout: Duration::from_secs(5),
        },
        Path::new(input["ca"].as_str().unwrap()),
    )
    .unwrap();
    let width = input["width"].as_u64().unwrap() as usize;
    let size = input["size"].as_u64().unwrap() as usize;
    let count = input["count"].as_u64().unwrap() as usize;
    let mut session = client.open_session().unwrap();
    let mut samples = Vec::with_capacity(count);
    for i in 0..=count {
        let rows: Vec<_> = (i * width..(i + 1) * width)
            .map(|n| {
                let mut bytes = vec![(n % 251) as u8; size];
                bytes[..4].copy_from_slice(&(n as u32).to_be_bytes());
                (format!("k/{n:05}"), bytes)
            })
            .collect();
        let entries: Vec<_> = rows
            .iter()
            .map(|(k, v)| (k.as_str(), v.as_slice()))
            .collect();
        let start = Instant::now();
        if width == 1 {
            let op = Operation::kv_put(entries[0].0, entries[0].1).unwrap();
            assert!(session.request(&op).unwrap().is_null());
        } else {
            session.kv_put_many(&entries).unwrap();
        }
        let ns = start.elapsed().as_nanos();
        if i > 0 {
            samples.push(ns);
        }
    }
    println!("{}", serde_json::to_string(&samples).unwrap());
}
