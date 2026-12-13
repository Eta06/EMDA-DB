//! Loopback-only Rust client for scripts/benchmarks/tls_identity_pilot.py.
use database_engine::remote::{Client, ClientOptions, Error, Operation};
use rustls::CertificateError;
use serde_json::Value;
use std::net::Ipv4Addr;
use std::path::Path;
use std::time::Duration;

#[derive(Debug, Clone, Copy)]
enum CrlResult {
    Valid,
    Revoked,
    Expired,
    Unknown,
    BadSignature,
}

fn main() {
    let input: Value = serde_json::from_reader(std::io::stdin().lock()).unwrap();
    let label = input["label"].as_str().unwrap();
    let port = u16::try_from(input["port"].as_u64().unwrap()).unwrap();
    let options = |name: &str| ClientOptions {
        address: (Ipv4Addr::LOCALHOST, port).into(),
        server_name: name.into(),
        project: input["project"].as_str().unwrap().into(),
        credential: "operator".into(),
        token: input["token"].as_str().unwrap().into(),
        timeout: Duration::from_secs(5),
    };
    let ca = input["ca"].as_str().unwrap();
    let make = |bytes| Client::with_ca_pem_and_server_crl(options("localhost"), ca, bytes);
    if input["rotation"] == "expired-root" {
        for result in [Client::with_ca_pem(options("localhost"), ca), make(vec![])] {
            assert!(matches!(
                result,
                Err(Error::InvalidInput(
                    "trust bundle is outside its validity window"
                ))
            ));
        }
        println!("REJECTED {label} Rust client expired-root (expected)");
        return;
    }
    if input["rotation"] == "chain-crls" {
        let paths = &input["chainCrls"];
        let read = |name: &str| std::fs::read(paths[name].as_str().unwrap()).unwrap();
        let chain = |leaf, issuer| {
            Client::with_ca_pem_and_server_chain_crls(options("localhost"), ca, leaf, issuer)
        };
        for invalid in [
            vec![],
            vec![0xff],
            vec![0; 1024 * 1024 + 1],
            read("revoked_leaf"),
        ] {
            assert!(matches!(
                chain(read("leaf"), invalid),
                Err(Error::InvalidInput(_))
            ));
        }
        for (leaf, issuer, expected) in [
            ("leaf", "root", CrlResult::Valid),
            ("revoked_leaf", "root", CrlResult::Revoked),
            ("leaf", "revoked_ca", CrlResult::Revoked),
            ("stale_leaf", "root", CrlResult::Expired),
            ("leaf", "stale_ca", CrlResult::Expired),
            ("leaf", "damaged", CrlResult::BadSignature),
            ("foreign", "root", CrlResult::Unknown),
            ("leaf", "foreign", CrlResult::Unknown),
        ] {
            let peer = chain(read(leaf), read(issuer)).unwrap();
            check_crl(&peer, expected);
        }
        println!("PASSED {label} Rust client chain CRLs request and session");
        return;
    }
    if let Some(directory) = input["crlDirectory"].as_str() {
        for invalid in [vec![], vec![0xff]] {
            assert!(matches!(make(invalid), Err(Error::InvalidInput(_))));
        }
        let revoked = input["leaf"] == "revoked";
        for (file, expected) in [
            ("before", CrlResult::Valid),
            (
                "current",
                if revoked {
                    CrlResult::Revoked
                } else {
                    CrlResult::Valid
                },
            ),
            ("other/current", CrlResult::Unknown),
            ("damaged", CrlResult::BadSignature),
            ("stale", CrlResult::Expired),
        ] {
            let der = std::fs::read(Path::new(directory).join(format!("{file}.der"))).unwrap();
            let peer = make(der).unwrap();
            check_crl(&peer, expected);
            println!(
                "PASSED {label} Rust {} {file} CRL request and session",
                input["leaf"]
            );
        }
        return;
    }
    let client = |name: &str, root: &str| {
        Client::with_ca_pem(options(name), input[root].as_str().unwrap()).unwrap()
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
    if input["rotation"] == "expired" || input["expired"] == true {
        let case = input["rotation"].as_str().unwrap_or("expired leaf");
        refuse(peer, case, |e| {
            matches!(
                e,
                CertificateError::Expired | CertificateError::ExpiredContext { .. }
            )
        });
        return;
    }
    if let Some(case) = input["rotation"].as_str() {
        match case {
            "read" => {
                let mut session = peer.open_session().unwrap();
                let value = session
                    .request(&Operation::KvGet { key: "marker" })
                    .unwrap();
                assert_eq!(value.as_str().unwrap(), input["marker"].as_str().unwrap());
                println!("PASSED {label} Rust client marker read");
            }
            "signature" => refuse(peer, case, |e| matches!(e, CertificateError::BadSignature)),
            "missing" | "untrusted" => {
                refuse(peer, case, |e| matches!(e, CertificateError::UnknownIssuer))
            }
            _ => panic!("unexpected rotation case"),
        }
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

fn check_crl(peer: &Client, expected: CrlResult) {
    for session in [false, true] {
        let result = if session {
            peer.open_session()
                .and_then(|mut s| s.request(&Operation::ProjectStatus))
        } else {
            peer.request(&Operation::ProjectStatus)
        };
        if matches!(expected, CrlResult::Valid) {
            assert_eq!(result.unwrap()["storage"], "open");
            continue;
        }
        let Err(Error::Connect(error)) = result else {
            panic!("expected a handshake refusal for {expected:?}");
        };
        let reason = error
            .get_ref()
            .and_then(|e| e.downcast_ref::<rustls::Error>())
            .unwrap();
        use rustls::Error::{InvalidCertRevocationList, InvalidCertificate};
        assert!(
            matches!(
                (expected, reason),
                (
                    CrlResult::Revoked,
                    InvalidCertificate(CertificateError::Revoked)
                ) | (
                    CrlResult::Expired,
                    InvalidCertificate(
                        CertificateError::ExpiredRevocationListContext { .. }
                            | CertificateError::ExpiredRevocationList
                    )
                ) | (
                    CrlResult::Unknown,
                    InvalidCertificate(CertificateError::UnknownRevocationStatus)
                ) | (
                    CrlResult::BadSignature,
                    InvalidCertRevocationList(rustls::CertRevocationListError::BadSignature)
                )
            ),
            "{expected:?}: {reason:?}"
        );
    }
}
