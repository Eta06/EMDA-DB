//! Loopback-only Rust client for scripts/benchmarks/tls_identity_pilot.py.
use database_engine::remote::{Client, ClientOptions, Error, Operation};
use rustls::CertificateError;
use serde_json::Value;
use std::net::Ipv4Addr;
use std::time::Duration;

fn main() {
    let input: Value = serde_json::from_reader(std::io::stdin().lock()).unwrap();
    let label = input["label"].as_str().unwrap();
    let port = u16::try_from(input["port"].as_u64().unwrap()).unwrap();
    let client = |name: &str, root: &str| {
        Client::with_ca_pem(
            ClientOptions {
                address: (Ipv4Addr::LOCALHOST, port).into(),
                server_name: name.into(),
                project: input["project"].as_str().unwrap().into(),
                credential: "operator".into(),
                token: input["token"].as_str().unwrap().into(),
                timeout: Duration::from_secs(5),
            },
            input[root].as_str().unwrap(),
        )
        .unwrap()
    };
    let refuse = |peer: Client, case: &str, expected: fn(&CertificateError) -> bool| {
        let error = match peer.open_session() {
            Err(Error::Connect(error)) => error,
            Err(error) => panic!("unexpected {case} failure: {error}"),
            Ok(_) => panic!("accepted {case}"),
        };
        let Some(rustls::Error::InvalidCertificate(reason)) = error
            .get_ref()
            .and_then(|e| e.downcast_ref::<rustls::Error>())
        else {
            panic!("unexpected {case} connection error: {error}");
        };
        assert!(expected(reason), "unexpected {case} reason: {reason:?}");
        println!("REJECTED {label} Rust client {case} (expected)");
    };
    let peer = client("localhost", "ca");
    if input["expired"].as_bool().unwrap() {
        refuse(peer, "expired leaf", |e| {
            matches!(
                e,
                CertificateError::Expired | CertificateError::ExpiredContext { .. }
            )
        });
        return;
    }
    let status = peer
        .open_session()
        .unwrap()
        .request(&Operation::ProjectStatus)
        .unwrap();
    assert_eq!(status["storage"], "open");
    println!("PASSED {label} Rust client authenticated project_status=open");
    refuse(client("localhost", "wrongCa"), "wrong root", |e| {
        matches!(e, CertificateError::UnknownIssuer)
    });
    refuse(client("wrong-name.invalid", "ca"), "wrong name", |e| {
        matches!(
            e,
            CertificateError::NotValidForName | CertificateError::NotValidForNameContext { .. }
        )
    });
}
