#![cfg(feature = "server")]

use database_engine::remote::{Client, ClientOptions, Error, Operation};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::io::{BufRead, BufReader};
use std::net::SocketAddr;
use std::os::unix::fs::DirBuilderExt;
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::time::Duration;

struct Server(Child);

impl Server {
    fn start(config: &Path) -> (Self, SocketAddr) {
        let mut server = Self(
            Command::new(env!("CARGO_BIN_EXE_emda-server"))
                .arg(config)
                .stdout(Stdio::piped())
                .spawn()
                .unwrap(),
        );
        let mut ready = String::new();
        BufReader::new(server.0.stdout.take().unwrap())
            .read_line(&mut ready)
            .unwrap();
        let address = ready
            .trim()
            .strip_prefix("READY ")
            .unwrap()
            .parse()
            .unwrap();
        (server, address)
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        let _ = self.0.kill();
        self.0.wait().unwrap();
    }
}

#[test]
fn session_exchanges_are_scoped_and_survive_process_exit() {
    let fixture = tempfile::tempdir().unwrap();
    let cert = fixture.path().join("cert.pem");
    let key = fixture.path().join("key.pem");
    assert!(
        Command::new("openssl")
            .args([
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=DNS:localhost",
                "-addext",
                "basicConstraints=critical,CA:FALSE",
                "-keyout",
            ])
            .arg(&key)
            .arg("-out")
            .arg(&cert)
            .stderr(Stdio::null())
            .status()
            .unwrap()
            .success()
    );
    let data_root = fixture.path().join("data");
    std::fs::DirBuilder::new()
        .mode(0o700)
        .create(&data_root)
        .unwrap();
    let config = fixture.path().join("server.json");
    let credential = |id, role, byte| {
        json!({
            "id": id,
            "role": role,
            "expires_unix_seconds": 4102444800u64,
            "token_sha256": format!("{:x}", Sha256::digest([byte; 32])),
        })
    };
    std::fs::write(
        &config,
        serde_json::to_vec(&json!({
            "bind": "127.0.0.1:0",
            "data_root": data_root,
            "tls_cert": cert,
            "tls_key": key,
            "max_connections": 8,
            "timeout_ms": 3000,
            "projects": [{
                "id": "app",
                "max_in_flight": 4,
                "max_live_keys_per_store": 128,
                "data_log_bytes": 65536,
                "sql_log_bytes": 65536,
                "credentials": [credential("owner", "admin", 1), credential("reader", "read", 2)],
            }],
        }))
        .unwrap(),
    )
    .unwrap();
    let client = |address, credential: &str, token: &str| {
        Client::with_ca_pem(
            ClientOptions {
                address,
                server_name: "localhost".into(),
                project: "app".into(),
                credential: credential.into(),
                token: token.repeat(32),
                timeout: Duration::from_secs(3),
            },
            &cert,
        )
        .unwrap()
    };
    let get = Operation::KvGet { key: "key" };
    let put = |value: &str| Operation::KvPut {
        key: "key",
        value_hex: value.into(),
    };
    let (server, address) = Server::start(&config);
    let owner = client(address, "owner", "01");
    let reader = client(address, "reader", "02");
    let mut writes = owner.open_session().unwrap();
    let mut reads = reader.open_session().unwrap();
    assert_eq!(reads.request(&get).unwrap(), Value::Null);
    writes.request(&put("a1")).unwrap();
    assert_eq!(reads.request(&get).unwrap(), "a1");
    assert!(matches!(reads.request(&put("a2")), Err(Error::Server(code)) if code == "forbidden"));
    assert_eq!(reads.request(&get).unwrap(), "a1");
    assert_eq!(owner.request(&get).unwrap(), "a1");
    // Four copies hit the exact aggregate budget. One more byte must
    // refuse the entire batch without retiring the authenticated session.
    let value: Vec<_> = (0..=255u8).cycle().take(127 * 1024 / 4).collect();
    writes
        .request(&Operation::kv_put("large", &value).unwrap())
        .unwrap();
    let batch = ["large", "large", "large", "large"];
    assert!(matches!(
        reads.kv_get_many(&["large", "large", "large", "large", "key"]),
        Err(Error::Server(code)) if code == "limit"
    ));
    assert_eq!(
        reads.kv_get_many(&batch).unwrap(),
        vec![Some(value.clone()); 4]
    );
    drop(server);

    assert!(matches!(
        writes.request(&put("a3")),
        Err(Error::ResponseUnknown(_))
    ));
    assert!(matches!(writes.request(&put("a3")), Err(Error::Connect(_))));
    let (_reopened, address) = Server::start(&config);
    let reader = client(address, "reader", "02");
    assert_eq!(reader.open_session().unwrap().request(&get).unwrap(), "a1");
    assert_eq!(reader.kv_get_many(&batch).unwrap(), vec![Some(value); 4]);
}
