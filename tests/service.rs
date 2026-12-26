#![cfg(feature = "server")]

use rustls::crypto::aws_lc_rs;
use rustls::pki_types::{CertificateDer, ServerName, pem::PemObject};
use rustls::{ClientConfig, ClientConnection, NamedGroup, RootCertStore, StreamOwned};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::sync::Arc;
use std::time::Duration;

const ADMIN: &str = "0101010101010101010101010101010101010101010101010101010101010101";
const READER: &str = "0202020202020202020202020202020202020202020202020202020202020202";
const WRITER: &str = "0303030303030303030303030303030303030303030303030303030303030303";
const OTHER: &str = "0404040404040404040404040404040404040404040404040404040404040404";
const EXPIRED: &str = "0505050505050505050505050505050505050505050505050505050505050505";

#[cfg(feature = "packed-sql")]
#[test]
fn tls_packed_overlay_rolls_over_in_maintenance_and_reopens() {
    use std::os::unix::fs::PermissionsExt;
    use std::time::Instant;

    let fixture = Fixture::new();
    let config_path = fixture.dir.path().join("server.json");
    let directory = fixture.dir.path().join("projects/alpha/sql");
    let key_file = fixture.dir.path().join("packed.key");
    fs::write(&key_file, [53; 32]).unwrap();
    fs::set_permissions(&key_file, fs::Permissions::from_mode(0o600)).unwrap();
    let mut config: Value = serde_json::from_slice(&fs::read(&config_path).unwrap()).unwrap();
    config["projects"][0]["max_live_keys_per_store"] = json!(2048);
    config["projects"][0]["sql_log_bytes"] = json!(1 << 20);
    fs::write(&config_path, config.to_string()).unwrap();
    let write = |server: &Running, statement: &str| {
        let result = fixture.send(
            server,
            "alpha",
            "admin",
            ADMIN,
            json!({"op":"sql", "statement":statement}),
        );
        assert_eq!(result["ok"], true, "{statement}: {result}");
    };
    {
        let server = fixture.start();
        write(
            &server,
            "CREATE TABLE events (id INTEGER PRIMARY KEY, n INTEGER NOT NULL)",
        );
        for start in (0..1025).step_by(64) {
            let rows = (start..(start + 64).min(1025))
                .map(|id| format!("({id},1)"))
                .collect::<Vec<_>>()
                .join(",");
            write(&server, &format!("INSERT INTO events VALUES {rows}"));
        }
    }
    let prepared = Command::new(env!("CARGO_BIN_EXE_emda-server"))
        .arg("prepare-packed-sql")
        .arg(&directory)
        .arg("events")
        .arg(&key_file)
        .output()
        .unwrap();
    assert!(prepared.status.success(), "{prepared:?}");
    let path = directory.join("packed.scan");
    let previous = fs::read(&path).unwrap();
    config["projects"][0]["packed_sql"] = json!({"table":"events","key_file":key_file});
    config["projects"][0]["idle_timeout_ms"] = json!(500);
    fs::write(config_path, config.to_string()).unwrap();
    let read = |server: &Running, total| {
        let result = fixture.send(
            server,
            "alpha",
            "reader",
            READER,
            json!({"op":"sql_read","statement":"SELECT SUM(n) FROM events"}),
        );
        assert_eq!(result["result"]["rows"], json!([[total]]), "{result}");
    };
    let mut server = fixture.start();
    read(&server, 1025);
    for start in (0..1025).step_by(64) {
        write(
            &server,
            &format!(
                "UPDATE events SET n=2 WHERE id>={start} AND id<{}",
                start + 64
            ),
        );
        read(&server, 1025 + (start + 64).min(1025));
    }
    let deadline = Instant::now() + Duration::from_secs(5);
    let updated = loop {
        let current = fs::read(&path).unwrap();
        if current != previous {
            break current;
        }
        assert!(
            Instant::now() < deadline,
            "packed maintenance did not publish"
        );
        read(&server, 2050);
        std::thread::sleep(Duration::from_millis(20));
    };
    read(&server, 2050);
    wait_for_store_release(&directory.join("store.lock"));
    let state = fixture.send(
        &server,
        "alpha",
        "admin",
        ADMIN,
        json!({"op":"project_status"}),
    );
    assert_eq!(state["result"]["storage"], "closed");
    read(&server, 2050);
    let pid = rustix::process::Pid::from_raw(server.child.id() as i32).unwrap();
    rustix::process::kill_process(pid, rustix::process::Signal::TERM).unwrap();
    assert!(server.child.wait().unwrap().success());
    drop(server);
    let server = fixture.start();
    read(&server, 2050);
    read(&server, 2050);
    assert_eq!(fs::read(&path).unwrap(), updated);
}

#[cfg(feature = "packed-sql")]
#[test]
fn tls_packed_projection_refreshes_writes_and_rejects_schema_changes() {
    use std::os::unix::fs::{FileExt, PermissionsExt};

    let fixture = Fixture::new();
    let config_path = fixture.dir.path().join("server.json");
    let directory = fixture.dir.path().join("projects/alpha/sql");
    let key_file = fixture.dir.path().join("packed.key");
    fs::write(&key_file, [53; 32]).unwrap();
    fs::set_permissions(&key_file, fs::Permissions::from_mode(0o600)).unwrap();
    let admin = |server: &Running, statement| {
        fixture.send(
            server,
            "alpha",
            "admin",
            ADMIN,
            json!({"op":"sql", "statement":statement}),
        )
    };
    {
        let server = fixture.start();
        for sql in [
            "CREATE TABLE events (id INTEGER PRIMARY KEY, n INTEGER NOT NULL)",
            "INSERT INTO events VALUES (1,5),(2,7)",
        ] {
            let result = admin(&server, sql);
            assert_eq!(result["ok"], true, "{result}");
        }
    }
    let prepared = Command::new(env!("CARGO_BIN_EXE_emda-server"))
        .arg("prepare-packed-sql")
        .arg(&directory)
        .arg("events")
        .arg(&key_file)
        .output()
        .unwrap();
    assert!(prepared.status.success(), "{prepared:?}");
    let projection = directory.join("packed.scan");
    let bytes = fs::read(&projection).unwrap();

    let mut config: Value = serde_json::from_slice(&fs::read(&config_path).unwrap()).unwrap();
    let project = &mut config["projects"][0];
    project["packed_sql"] = json!({"table":"events", "key_file":key_file});
    project["credentials"][1]["scope"] = json!({"sql_tables":{"events":"read"}});
    project["credentials"][2]["scope"] = json!({"sql_tables":{"other":"read"}});
    project["idle_timeout_ms"] = json!(1000);
    fs::write(&config_path, config.to_string()).unwrap();
    let read = |server: &Running, credential, token| {
        fixture.send(
            server,
            "alpha",
            credential,
            token,
            json!({"op":"sql_read", "statement":"SELECT SUM(n) FROM events"}),
        )
    };
    {
        let server = fixture.start();
        for _ in 0..2 {
            assert_eq!(
                read(&server, "reader", READER)["result"]["rows"],
                json!([[12]])
            );
        }
        assert_eq!(fs::read(&projection).unwrap(), bytes);

        let offset = bytes.len() - 33;
        let set_last_payload_byte = |byte| {
            fs::OpenOptions::new()
                .write(true)
                .open(&projection)
                .unwrap()
                .write_all_at(&[byte], offset as u64)
                .unwrap();
        };
        set_last_payload_byte(bytes[offset] ^ 1);
        assert_eq!(read(&server, "writer", WRITER), error("forbidden"));
        assert_eq!(read(&server, "reader", READER), error("internal"));
        set_last_payload_byte(bytes[offset]);
        assert_eq!(
            admin(&server, "UPDATE events SET n=27 WHERE id=1")["ok"],
            true
        );
        assert_eq!(
            read(&server, "reader", READER)["result"]["rows"],
            json!([[34]])
        );
        assert_eq!(fs::read(&projection).unwrap(), bytes);
        // A read after the write reused the original packed file plus its
        // verified overlay. Damage confirms the refreshed path still uses it.
        set_last_payload_byte(bytes[offset] ^ 1);
        assert_eq!(read(&server, "reader", READER), error("internal"));
        assert_eq!(
            admin(&server, "ALTER TABLE events ADD COLUMN extra INT")["ok"],
            true
        );
        assert_eq!(
            read(&server, "reader", READER)["result"]["rows"],
            json!([[34]])
        );
    }
    let server = fixture.start();
    assert_eq!(
        read(&server, "reader", READER)["result"]["rows"],
        json!([[34]])
    );
    assert_eq!(
        read(&server, "reader", READER)["result"]["rows"],
        json!([[34]])
    );
    assert_ne!(fs::read(projection).unwrap(), bytes);
}

fn hex_bytes(bytes: &[u8]) -> String {
    use std::fmt::Write as _;
    let mut hex = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        write!(&mut hex, "{byte:02x}").unwrap();
    }
    hex
}

struct Fixture {
    dir: tempfile::TempDir,
    tls: RootCertStore,
}

struct Running {
    child: Child,
    addr: SocketAddr,
}

#[test]
fn private_replication_exports_acknowledged_live_writes() {
    use database_engine::{Store, apply_encrypted_log_segment};
    use std::os::unix::fs::PermissionsExt;
    let fixture = Fixture::new();
    let root = fixture.dir.path();
    let config_path = root.join("server.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&config_path).unwrap()).unwrap();
    config["projects"].as_array_mut().unwrap().truncate(1);
    fs::write(&config_path, config.to_string()).unwrap();
    drop(fixture.start());
    let base = root.join("base");
    let key = [45; 32];
    Store::open(root.join("projects/alpha/data"))
        .unwrap()
        .backup_encrypted_detailed(&base, &key, Default::default())
        .unwrap();
    let boundary = Store::verify_encrypted_backup(&base, &key, 4096).unwrap();
    let key_path = root.join("archive.key");
    fs::write(&key_path, key).unwrap();
    fs::set_permissions(&key_path, fs::Permissions::from_mode(0o600)).unwrap();
    let socket_dir = root.join("r");
    fs::create_dir(&socket_dir).unwrap();
    fs::set_permissions(&socket_dir, fs::Permissions::from_mode(0o700)).unwrap();
    let replica_config = root.join("replication.json");
    fs::write(
        &replica_config,
        json!({
            "directory": socket_dir, "archive_key": key_path, "max_file_bytes": 16384,
            "max_scan_bytes": 131072, "timeout_ms": 3000,
        })
        .to_string(),
    )
    .unwrap();
    let binary = env!("CARGO_BIN_EXE_emda-server");
    let server = Fixture::wait_ready(
        Command::new(binary)
            .arg("--replication")
            .arg(&replica_config)
            .arg(&config_path)
            .stdout(Stdio::piped())
            .spawn()
            .unwrap(),
    );
    let socket = socket_dir.join("export.sock");
    assert_eq!(
        fs::symlink_metadata(&socket).unwrap().permissions().mode() & 0o777,
        0o600
    );
    let fetch = |kind: &str, start: u64, cap: u64| {
        Command::new(binary)
            .arg("replication-fetch")
            .arg(&socket)
            .arg(kind)
            .arg(start.to_string())
            .arg(cap.to_string())
            .output()
            .unwrap()
    };
    assert_eq!(fetch("data", boundary, 230).status.code(), Some(3));
    let checkpoint = fetch("checkpoint", 0, 230);
    assert!(checkpoint.status.success(), "{checkpoint:?}");
    assert_eq!(checkpoint.stdout.len(), 120);
    assert_eq!(&checkpoint.stdout[..8], b"EMDAPRJ1");
    assert_eq!(fetch("checkpoint", 1, 230).status.code(), Some(1));
    let put = |name: &str| {
        assert_eq!(
            fixture.send(
                &server,
                "alpha",
                "admin",
                ADMIN,
                json!({"op":"kv_put","key":name,"value_hex":"cafe"})
            )["ok"],
            true
        );
    };
    put("replicated");
    let single = fetch("data", boundary, 16384);
    assert!(single.status.success(), "{single:?}");
    let cap = single.stdout.len() as u64;
    put("second-key");
    assert_eq!(fetch("data", boundary, cap - 1).status.code(), Some(1));
    let output = fetch("data", boundary, cap);
    assert!(output.status.success(), "{output:?}");
    assert_eq!(output.stdout.len() as u64, cap);
    let segment = root.join("segment");
    fs::write(&segment, output.stdout).unwrap();
    let applied = root.join("applied");
    apply_encrypted_log_segment(&base, &segment, &applied, &key, Default::default()).unwrap();
    let next = Store::verify_encrypted_backup(&applied, &key, 4096).unwrap();
    assert!(next > boundary);
    let output = fetch("data", next, cap);
    assert!(output.status.success(), "{output:?}");
    fs::write(&segment, output.stdout).unwrap();
    let final_archive = root.join("final");
    apply_encrypted_log_segment(&applied, &segment, &final_archive, &key, Default::default())
        .unwrap();
    let final_end = Store::verify_encrypted_backup(&final_archive, &key, 4096).unwrap();
    assert!(final_end > next);
    assert_eq!(fetch("data", final_end, cap).status.code(), Some(3));
    assert_eq!(fetch("data", final_end + 1, cap).status.code(), Some(1));
    drop(server);
    assert_eq!(fetch("data", final_end, cap).status.code(), Some(75));
}

impl Drop for Running {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

#[test]
fn private_kv_freeze_preserves_the_final_checkpoint_across_worker_restart() {
    use database_engine::Store;
    use database_engine::kv_shard::FreezeReceipt;
    use database_engine::remote::{
        Client, ClientOptions, Error, Operation, ShardedKv, kv_shard_index,
    };
    use std::os::unix::fs::PermissionsExt;

    let fixture = Fixture::new();
    let root = fixture.dir.path();
    let config_path = root.join("server.json");
    let replication_config = root.join("replication.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&config_path).unwrap()).unwrap();
    config["projects"].as_array_mut().unwrap().truncate(1);
    config["projects"][0]["kv_shard"] = json!({"layout":"before", "index":0, "count":2});
    fs::write(&config_path, config.to_string()).unwrap();
    let key = [10; 32];
    let key_path = root.join("archive.key");
    fs::write(&key_path, key).unwrap();
    fs::set_permissions(&key_path, fs::Permissions::from_mode(0o600)).unwrap();
    let control = root.join("r");
    fs::create_dir(&control).unwrap();
    fs::set_permissions(&control, fs::Permissions::from_mode(0o700)).unwrap();
    let socket = control.join("export.sock");
    let marker = root.join("projects/alpha/kv-writes-frozen");
    let binary = env!("CARGO_BIN_EXE_emda-server");
    let start = |allow: bool, scan: u64| {
        fs::write(
            &replication_config,
            json!({"directory": control, "archive_key": key_path, "max_file_bytes": 8192,
                   "max_scan_bytes": scan, "timeout_ms": 3000, "allow_kv_freeze": allow})
            .to_string(),
        )
        .unwrap();
        Fixture::wait_ready(
            Command::new(binary)
                .arg("--replication")
                .arg(&replication_config)
                .arg(&config_path)
                .stdout(Stdio::piped())
                .spawn()
                .unwrap(),
        )
    };
    let make_client = |server: &Running| {
        Client::new(
            ClientOptions {
                address: server.addr,
                server_name: "localhost".into(),
                project: "alpha".into(),
                credential: "admin".into(),
                token: ADMIN.into(),
                timeout: Duration::from_secs(3),
            },
            fixture.tls.clone(),
        )
        .unwrap()
    };
    let route = |server: &Running| {
        ShardedKv::new(
            "before".into(),
            vec![make_client(server), make_client(server)],
        )
        .unwrap()
    };
    let transition = "ab".repeat(32);
    let freeze = |id: &str| {
        Command::new(binary)
            .arg("replication-freeze")
            .arg(&socket)
            .arg(id)
            .output()
            .unwrap()
    };
    let name = (0..)
        .map(|n| format!("key-{n}"))
        .find(|name| kv_shard_index(name, 2) == Some(0))
        .unwrap();
    let put = |value| Operation::kv_put(&name, &[value]).unwrap();
    let get = Operation::KvGet { key: &name };

    let server = start(false, 65_536);
    assert!(!freeze(&transition).status.success());
    assert!(!marker.exists());
    route(&server).request(&put(1)).unwrap();
    drop(server);

    let server = start(true, 1);
    let output = freeze(&transition);
    assert!(!output.status.success());
    assert!(output.stdout.is_empty());
    assert!(!marker.exists());
    route(&server).request(&put(2)).unwrap();
    drop(server);

    let server = start(true, 65_536);
    let through_tls = route(&server);
    through_tls.request(&put(3)).unwrap();
    let output = freeze(&transition);
    assert!(output.status.success(), "{output:?}");
    let receipt: FreezeReceipt = serde_json::from_slice(&output.stdout).unwrap();
    let final_checkpoint = Command::new(binary)
        .arg("replication-fetch")
        .arg(&socket)
        .args(["checkpoint", "0", "4096"])
        .output()
        .unwrap();
    assert!(final_checkpoint.status.success(), "{final_checkpoint:?}");
    let final_checkpoint: [u8; 120] = final_checkpoint.stdout.try_into().unwrap();
    receipt.verify(&final_checkpoint, &key).unwrap();
    assert_eq!(receipt.body.project, "alpha");
    assert_eq!(receipt.body.shard.index, 0);
    assert_eq!(receipt.body.shard.layout, "before");
    assert_eq!(receipt.body.transition, [0xab; 32]);
    assert!(receipt.verify(&final_checkpoint, &[0; 32]).is_err());
    assert!(receipt.verify(&[0; 120], &key).is_err());
    assert_eq!(
        fs::read(&marker).unwrap(),
        [[0xab; 32], receipt.body.checkpoint_sha256].concat(),
    );
    let assert_frozen = |server: &Running| {
        let shard = route(server);
        for operation in [put(4), Operation::KvDelete { key: &name }] {
            assert!(
                matches!(shard.request(&operation), Err(Error::Server(code)) if code == "write_frozen")
            );
        }
        assert_eq!(shard.request(&get).unwrap(), "03");
        assert_eq!(
            make_client(server)
                .request(&Operation::ProjectStatus)
                .unwrap()["kv_write_state"],
            "frozen"
        );
    };
    assert_frozen(&server);
    assert!(!freeze(&"cd".repeat(32)).status.success());
    drop(server);

    let server = start(true, 65_536);
    assert_frozen(&server);
    let retry = freeze(&transition);
    assert!(retry.status.success(), "{retry:?}");
    assert_eq!(retry.stdout, output.stdout);
    drop(server);

    let server = fixture.start();
    assert_frozen(&server);
    drop(server);

    // A tool or old binary with direct disk access can bypass the live gate.
    // Even with the same transition, the current server cannot attest to
    // different bytes after an offline edit.
    Store::open(root.join("projects/alpha/data"))
        .unwrap()
        .put(format!("K{name}").as_bytes(), b"out of band")
        .unwrap();
    let _server = start(true, 65_536);
    let altered = freeze(&transition);
    assert!(!altered.status.success(), "{altered:?}");
    assert!(altered.stdout.is_empty());
}

impl Fixture {
    fn new() -> Self {
        Self::with_certificate_key(&["rsa:2048"])
    }

    fn with_certificate_key(key_options: &[&str]) -> Self {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(root, fs::Permissions::from_mode(0o700)).unwrap();
        fs::write(
            root.join("tls.cnf"),
            "[req]
distinguished_name=dn
prompt=no
x509_extensions=extensions
[dn]
CN=localhost
[extensions]
subjectAltName=DNS:localhost
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
",
        )
        .unwrap();
        let status = Command::new("openssl")
            .current_dir(root)
            .args(["req", "-x509", "-newkey"])
            .args(key_options)
            .args([
                "-nodes", "-days", "1", "-config", "tls.cnf", "-keyout", "key.pem", "-out",
                "cert.pem",
            ])
            .stderr(Stdio::null())
            .status()
            .unwrap();
        assert!(
            status.success(),
            "openssl must generate the local TLS test certificate"
        );

        let mut tls = RootCertStore::empty();
        tls.add(CertificateDer::from_pem_file(root.join("cert.pem")).unwrap())
            .unwrap();
        // Keep certificate and configuration files outside the storage root.
        let data = root.join("projects");
        fs::create_dir(&data).unwrap();
        fs::set_permissions(&data, fs::Permissions::from_mode(0o700)).unwrap();
        let project = |id, credentials| {
            json!({
                "id": id, "data_log_bytes": 4096, "sql_log_bytes": 16_384,
                "max_live_keys_per_store": 128, "max_in_flight": 1, "credentials": credentials,
            })
        };
        fs::write(
            root.join("server.json"),
            json!({
                "bind": "127.0.0.1:0", "data_root": data, "tls_cert": root.join("cert.pem"),
                "tls_key": root.join("key.pem"), "max_connections": 8, "timeout_ms": 3000,
                "projects": [
                    project("alpha", vec![credential("admin", ADMIN, "admin", u64::MAX),
                        credential("reader", READER, "read", u64::MAX),
                        credential("writer", WRITER, "write", u64::MAX),
                        credential("expired", EXPIRED, "admin", 1)]),
                    project("beta", vec![credential("admin", OTHER, "admin", u64::MAX)]),
                ]
            })
            .to_string(),
        )
        .unwrap();
        Self { dir, tls }
    }

    fn start(&self) -> Running {
        Self::wait_ready(launch(&self.dir.path().join("server.json")))
    }

    fn wait_ready(mut child: Child) -> Running {
        let mut line = String::new();
        BufReader::new(child.stdout.take().unwrap())
            .read_line(&mut line)
            .unwrap();
        let addr = line
            .trim()
            .strip_prefix("READY ")
            .expect("server started")
            .parse()
            .unwrap();
        Running { child, addr }
    }

    fn connection(
        &self,
        server: &Running,
        classical_only: bool,
    ) -> StreamOwned<ClientConnection, TcpStream> {
        let mut provider = aws_lc_rs::default_provider();
        if classical_only {
            provider.kx_groups = vec![aws_lc_rs::kx_group::X25519];
        }
        let cfg = ClientConfig::builder_with_provider(Arc::new(provider))
            .with_protocol_versions(&[&rustls::version::TLS13])
            .unwrap()
            .with_root_certificates(self.tls.clone())
            .with_no_client_auth();
        let connection =
            ClientConnection::new(Arc::new(cfg), ServerName::try_from("localhost").unwrap())
                .unwrap();
        let socket = TcpStream::connect_timeout(&server.addr, Duration::from_secs(3)).unwrap();
        socket
            .set_read_timeout(Some(Duration::from_secs(4)))
            .unwrap();
        socket
            .set_write_timeout(Some(Duration::from_secs(4)))
            .unwrap();
        StreamOwned::new(connection, socket)
    }

    fn send(
        &self,
        server: &Running,
        project: &str,
        identity: &str,
        token: &str,
        operation: Value,
    ) -> Value {
        let stream = self.connection(server, false);
        self.send_on(stream, project, identity, token, operation)
    }

    fn send_on(
        &self,
        mut stream: StreamOwned<ClientConnection, TcpStream>,
        project: &str,
        identity: &str,
        token: &str,
        operation: Value,
    ) -> Value {
        let request = json!({"version": 1, "project": project, "credential": identity,
            "token": token, "operation": operation});
        let body = request.to_string();
        stream
            .write_all(&(body.len() as u32).to_be_bytes())
            .unwrap();
        stream.write_all(body.as_bytes()).unwrap();
        let response = response(&mut stream);
        assert_eq!(
            stream.conn.negotiated_key_exchange_group().unwrap().name(),
            NamedGroup::X25519MLKEM768
        );
        assert_eq!(
            stream.conn.negotiated_cipher_suite().unwrap().suite(),
            rustls::CipherSuite::TLS13_AES_256_GCM_SHA384
        );
        assert_eq!(stream.read(&mut [0; 1]).unwrap(), 0);
        response
    }
}

fn launch(config: &Path) -> Child {
    Command::new(env!("CARGO_BIN_EXE_emda-server"))
        .arg(config)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .spawn()
        .unwrap()
}

fn write_private_fixture(path: &Path, contents: impl AsRef<[u8]>) {
    use std::os::unix::fs::OpenOptionsExt;

    fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(path)
        .unwrap()
        .write_all(contents.as_ref())
        .unwrap();
}

fn credential(id: &str, token: &str, role: &str, expiry: u64) -> Value {
    let token: Vec<_> = token
        .as_bytes()
        .chunks_exact(2)
        .map(|chunk| u8::from_str_radix(std::str::from_utf8(chunk).unwrap(), 16).unwrap())
        .collect();
    json!({"id": id, "token_sha256": format!("{:x}", Sha256::digest(token)),
        "role": role, "expires_unix_seconds": expiry})
}

fn response(stream: &mut impl Read) -> Value {
    let mut size = [0; 4];
    stream.read_exact(&mut size).unwrap();
    let len = u32::from_be_bytes(size) as usize;
    assert!(len <= 256 * 1024);
    let mut message = vec![0; len];
    stream.read_exact(&mut message).unwrap();
    serde_json::from_slice(&message).unwrap()
}

fn error(code: &str) -> Value {
    json!({"ok": false, "error": code})
}

#[test]
fn transactional_sha256_preserves_staging_and_read_set_conflicts() {
    use database_engine::{CheckpointStore, Store, is_transaction_conflict};
    let dir = tempfile::tempdir().unwrap();
    let value = (0..(64 * 1024 * 3 + 1))
        .map(|i| i as u8)
        .collect::<Vec<_>>();
    let digest = |bytes: &[u8]| <[u8; 32]>::from(Sha256::digest(bytes));
    macro_rules! check {
        ($store:expr) => {{
            let store = $store;
            store.put(b"key", &value).unwrap();
            let error = store
                .transaction_with_read_set(|tx| {
                    assert_eq!(tx.get_sha256(b"key")?, Some(digest(&value)));
                    assert_eq!(tx.get_sha256(b"absent")?, None);
                    tx.put(b"staged", b"")?;
                    assert_eq!(tx.get_sha256(b"staged")?, Some(digest(b"")));
                    tx.delete(b"staged")?;
                    assert_eq!(tx.get_sha256(b"staged")?, None);
                    tx.put(b"staged", b"lost")?;
                    store.put(b"key", b"changed")?;
                    Ok(())
                })
                .unwrap_err();
            assert!(is_transaction_conflict(&error));
            assert_eq!(store.get(b"staged").unwrap(), None);
        }};
    }
    check!(
        Store::open_encrypted_with_limits(
            dir.path().join("encrypted"),
            &[9; 32],
            Default::default()
        )
        .unwrap()
    );
    let path = dir.path().join("plain");
    let checkpoint = dir.path().join("base");
    let digest = Store::open(&path)
        .unwrap()
        .checkpoint_to(&checkpoint)
        .unwrap();
    check!(CheckpointStore::open(path, checkpoint, &digest).unwrap());
}

#[test]
fn kv_get_frame_budget_precedes_payload_read_in_both_profiles() {
    use database_engine::{CheckpointStore, Store};
    use std::os::unix::fs::FileExt;

    const MAX: usize = (256 * 1024 - br#"{"ok":true,"result":""}"#.len()) / 2;
    let fixture = Fixture::new();
    let root = fixture.dir.path();
    let path = root.join("server.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    config["projects"][0]["data_log_bytes"] = json!(8 << 20);
    config["projects"][1]["economy_data_bytes"] = json!(64 << 20);
    fs::write(path, config.to_string()).unwrap();
    let get = |server: &Running, project: &str, key: &str| {
        let token = if project == "alpha" { ADMIN } else { OTHER };
        fixture.send(
            server,
            project,
            "admin",
            token,
            json!({"op":"kv_get", "key":key}),
        )
    };
    {
        let server = fixture.start();
        for project in ["alpha", "beta"] {
            assert_eq!(
                get(&server, project, "missing"),
                json!({"ok":true,"result":null})
            );
        }
    }
    let alpha = root.join("projects/alpha/data");
    let beta = root.join("projects/beta/data");
    {
        let ordinary = Store::open(&alpha).unwrap();
        let economy = CheckpointStore::open_managed_with_deltas(&beta).unwrap();
        for (key, bytes) in [
            ("Kempty", vec![]),
            ("Kexact", vec![0xab; MAX]),
            ("Kover", vec![0xcd; MAX + 1]),
            ("Kreplace", vec![0xee; MAX + 17]),
            ("Kremove", vec![0xee; MAX + 17]),
        ] {
            ordinary.put(key.as_bytes(), &bytes).unwrap();
            economy.put(key.as_bytes(), &bytes).unwrap();
        }
        let check = || {
            assert_eq!(
                economy.get_bounded(b"Kover", MAX).unwrap_err().kind(),
                std::io::ErrorKind::QuotaExceeded
            );
            assert_eq!(
                economy.get_bounded(b"Kexact", MAX).unwrap().unwrap().len(),
                MAX
            );
        };
        check();
        economy.publish_delta().unwrap();
        check();
        economy.fold_deltas_into_base().unwrap();
        check();
    }
    let server = fixture.start();
    for (project, dir) in [("alpha", alpha), ("beta", beta)] {
        assert_eq!(get(&server, project, "over"), error("limit"));
        assert_eq!(
            get(&server, project, "exact"),
            json!({"ok":true,"result":"ab".repeat(MAX)})
        );
        assert_eq!(
            get(&server, project, "empty"),
            json!({"ok":true,"result":""})
        );

        let send = |op| {
            fixture.send(
                &server,
                project,
                "admin",
                if project == "alpha" { ADMIN } else { OTHER },
                op,
            )
        };
        let digest = format!("{:x}", Sha256::digest(vec![0xee; MAX + 17]));
        let put = |expected: &str| json!({"op":"kv_compare_put","key":"replace","expected_sha256":expected,"value_hex":"09"});
        assert_eq!(send(put("missing")), error("conflict"));
        assert_eq!(send(put(&digest)), json!({"ok":true,"result":null}));
        assert_eq!(
            get(&server, project, "replace"),
            json!({"ok":true,"result":"09"})
        );
        assert_eq!(
            send(json!({"op":"kv_compare_delete","key":"remove","expected_sha256":digest})),
            json!({"ok":true,"result":null})
        );
        assert_eq!(
            get(&server, project, "remove"),
            json!({"ok":true,"result":null})
        );

        // Corrupt only disposable payloads after open. A refused read must
        // never reach log verification, while one that fits must still do so.
        let log = dir.join("records.log");
        let bytes = fs::read(&log).unwrap();
        let file = fs::OpenOptions::new().write(true).open(log).unwrap();
        for fill in [0xcd, 0xab] {
            let offset = bytes.windows(32).rposition(|s| s == [fill; 32]).unwrap() + 31;
            file.write_all_at(&[0], offset as u64).unwrap();
        }
        assert_eq!(get(&server, project, "over"), error("limit"));
        assert_eq!(get(&server, project, "exact"), error("internal"));
        assert_eq!(
            send(
                json!({"op":"kv_compare_put","key":"over","expected_sha256":"missing","value_hex":"01"})
            ),
            error("internal")
        );
        assert_eq!(
            send(json!({"op":"kv_compare_delete","key":"over","expected_sha256":"00".repeat(32)})),
            error("internal")
        );
    }
}

#[test]
fn remote_roles_project_boundaries_quota_and_reopen() {
    let fixture = Fixture::new();
    let server = fixture.start();
    let alpha = |op| fixture.send(&server, "alpha", "admin", ADMIN, op);
    let get = json!({"op": "kv_get", "key": "same"});
    let put = json!({"op": "kv_put", "key": "same", "value_hex": "00ff"});
    assert_eq!(alpha(put.clone()), json!({"ok": true, "result": null}));
    assert_eq!(
        fixture.send(&server, "beta", "admin", ADMIN, get.clone()),
        error("unauthorized")
    );
    assert_eq!(
        fixture.send(&server, "../alpha", "admin", ADMIN, get.clone()),
        error("unauthorized")
    );
    assert_eq!(
        fixture.send(&server, "alpha", "expired", EXPIRED, get.clone()),
        error("unauthorized")
    );
    assert_eq!(
        fixture.send(&server, "alpha", "reader", READER, put),
        error("forbidden")
    );
    assert_eq!(
        fixture.send(&server, "beta", "admin", OTHER, get.clone()),
        json!({"ok": true, "result": null})
    );

    let create = json!({"op":"document_create", "collection":"items", "schema":{"fields":[]}});
    assert_eq!(
        fixture.send(&server, "alpha", "writer", WRITER, create.clone()),
        error("forbidden")
    );
    assert_eq!(alpha(create)["ok"], true);
    let insert =
        json!({"op":"document_insert", "collection":"items", "id":"x", "document":{"n":5}});
    assert_eq!(
        fixture.send(&server, "alpha", "writer", WRITER, insert)["ok"],
        true
    );
    let document = json!({"op":"document_get", "collection":"items", "id":"x"});
    assert_eq!(alpha(document.clone())["result"], json!({"n":5}));

    let create =
        json!({"op":"sql", "statement":"CREATE TABLE items (id INTEGER PRIMARY KEY, n INTEGER)"});
    assert_eq!(
        fixture.send(&server, "alpha", "writer", WRITER, create.clone()),
        error("forbidden")
    );
    assert_eq!(alpha(create)["ok"], true); // The document collection has the same name.
    let insert = json!({"op":"sql", "statement":"INSERT INTO items VALUES (?, ?)", "params":[1, 9007199254740993_i64]});
    assert_eq!(
        fixture.send(&server, "alpha", "reader", READER, insert.clone()),
        error("forbidden")
    );
    assert_eq!(
        fixture.send(&server, "alpha", "writer", WRITER, insert)["ok"],
        true
    );
    let sql = json!({"op":"sql", "statement":"SELECT n FROM items WHERE id = 1"});
    assert_eq!(
        fixture.send(&server, "alpha", "reader", READER, sql.clone())["result"]["rows"],
        json!([[9007199254740993_i64]])
    );
    assert_eq!(
        fixture.send(&server, "beta", "admin", OTHER, sql.clone()),
        error("not_found")
    );

    assert_eq!(
        alpha(json!({"op":"kv_put", "key":"too-big", "value_hex":"aa".repeat(4096)})),
        error("limit")
    );
    assert_eq!(
        alpha(json!({"op":"kv_get", "key":"too-big"}))["result"],
        Value::Null
    );
    assert_eq!(
        fixture.send(
            &server,
            "beta",
            "admin",
            OTHER,
            json!({"op":"kv_put", "key":"same", "value_hex":"bbbb"})
        )["ok"],
        true
    );
    assert_eq!(alpha(get.clone())["result"], "00ff");
    drop(server);

    let server = fixture.start();
    assert_eq!(
        fixture.send(&server, "alpha", "admin", ADMIN, get.clone())["result"],
        "00ff"
    );
    assert_eq!(
        fixture.send(&server, "beta", "admin", OTHER, get)["result"],
        "bbbb"
    );
    assert_eq!(
        fixture.send(&server, "alpha", "admin", ADMIN, document)["result"],
        json!({"n":5})
    );
    assert_eq!(
        fixture.send(&server, "alpha", "admin", ADMIN, sql)["result"]["rows"],
        json!([[9007199254740993_i64]])
    );
}

// A closed socket, busy listener or timeout does not prove policy enforcement.
fn assert_handshake_refused(mut client: StreamOwned<ClientConnection, TcpStream>) {
    let error = client.conn.complete_io(&mut client.sock).unwrap_err();
    assert!(
        matches!(
            error
                .get_ref()
                .and_then(|cause| cause.downcast_ref::<rustls::Error>()),
            Some(rustls::Error::AlertReceived(
                rustls::AlertDescription::HandshakeFailure
            ))
        ),
        "{error:?}"
    );
}

#[test]
fn strict_tls_rejects_classical_clients_and_rejects_bad_frames() {
    let fixture = Fixture::new();
    let server = fixture.start();
    assert_handshake_refused(fixture.connection(&server, true));
    let mut hybrid = fixture.connection(&server, false);
    hybrid.write_all(&u32::MAX.to_be_bytes()).unwrap();
    assert_eq!(response(&mut hybrid), error("limit"));
    let mut hybrid = fixture.connection(&server, false);
    hybrid.write_all(&[0, 0, 0, 2, b'{', b'x']).unwrap();
    assert_eq!(response(&mut hybrid), error("invalid_request"));
}

#[test]
fn classical_compatibility_requires_explicit_opt_in() {
    let fixture = Fixture::new();
    let path = fixture.dir.path().join("server.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    config["require_hybrid_kex"] = false.into();
    fs::write(&path, config.to_string()).unwrap();
    let server = fixture.start();
    let mut stream = fixture.connection(&server, true);
    stream.conn.complete_io(&mut stream.sock).unwrap();
    assert_eq!(
        stream.conn.negotiated_key_exchange_group().unwrap().name(),
        NamedGroup::X25519
    );
}

#[test]
fn project_symlinks_and_hard_links_fail_at_startup() {
    let fixture = Fixture::new();
    let root = fixture.dir.path();
    std::os::unix::fs::symlink(root, root.join("projects/alpha")).unwrap();
    let rejected = launch(&root.join("server.json"))
        .wait_with_output()
        .unwrap();
    assert!(!rejected.status.success());
    fs::remove_file(root.join("projects/alpha")).unwrap();
    let server = fixture.start();
    drop(server);
    fs::hard_link(
        root.join("projects/alpha/data/store.lock"),
        root.join("projects/beta/data/foreign.lock"),
    )
    .unwrap();
    let rejected = launch(&root.join("server.json"))
        .wait_with_output()
        .unwrap();
    assert!(!rejected.status.success());
}

#[test]
fn stalled_tls_request_releases_the_global_connection_slot() {
    let fixture = Fixture::new();
    let path = fixture.dir.path().join("server.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    config["max_connections"] = 1.into();
    config["timeout_ms"] = 1500.into();
    fs::write(&path, config.to_string()).unwrap();
    let server = fixture.start();

    let mut stalled = fixture.connection(&server, false);
    stalled.conn.complete_io(&mut stalled.sock).unwrap();
    stalled.write_all(&[0, 0, 0, 32, b'{']).unwrap();
    let mut rejected = fixture.connection(&server, false);
    assert!(rejected.conn.complete_io(&mut rejected.sock).is_err());

    let start = std::time::Instant::now();
    assert!(stalled.read_exact(&mut [0]).is_err());
    assert!(start.elapsed() < Duration::from_secs(3));
    let retry_until = std::time::Instant::now() + Duration::from_secs(2);
    let available = loop {
        let mut attempt = fixture.connection(&server, false);
        if attempt.conn.complete_io(&mut attempt.sock).is_ok() {
            break attempt;
        }
        assert!(
            std::time::Instant::now() < retry_until,
            "connection slot remained busy"
        );
        std::thread::sleep(Duration::from_millis(10));
    };
    assert_eq!(
        fixture.send_on(
            available,
            "alpha",
            "admin",
            ADMIN,
            json!({"op":"kv_get","key":"x"})
        ),
        json!({"ok": true, "result": null})
    );
}

fn wait_for_store_release(path: &Path) {
    use fs2::FileExt;
    let lock = fs::File::open(path).unwrap();
    let deadline = std::time::Instant::now() + Duration::from_secs(5);
    loop {
        if lock.try_lock_exclusive().is_ok() {
            return;
        }
        assert!(
            std::time::Instant::now() < deadline,
            "idle store lock was not released"
        );
        std::thread::sleep(Duration::from_millis(20));
    }
}

#[test]
fn project_usage_is_admin_only_and_measures_closed_stores_without_waking() {
    use database_engine::remote::Operation;
    use std::os::unix::fs::{DirBuilderExt, MetadataExt, symlink};

    let fixture = Fixture::new();
    let path = fixture.dir.path().join("server.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    config["projects"][0]["idle_timeout_ms"] = 400.into();
    let mut scoped = config["projects"][0]["credentials"][3].clone();
    scoped["expires_unix_seconds"] = u64::MAX.into();
    scoped["scope"] = json!({"sql_tables":{"visible":"read"}});
    config["projects"][0]["credentials"][3] = scoped;
    fs::write(path, config.to_string()).unwrap();

    let server = fixture.start();
    let projects = fixture.dir.path().join("projects");
    let alpha = projects.join("alpha");
    let beta = projects.join("beta");
    let operation = serde_json::to_value(Operation::ProjectUsage).unwrap();
    let usage = || fixture.send(&server, "alpha", "admin", ADMIN, operation.clone());
    let storage = || {
        fixture.send(
            &server,
            "alpha",
            "admin",
            ADMIN,
            json!({"op":"project_status"}),
        )["result"]["storage"]
            .clone()
    };

    assert_eq!(storage(), "closed");
    assert_eq!(
        usage()["result"],
        json!({
            "data":{"records_file_bytes":0,"records_allocated_bytes":0,"log_limit_bytes":4096},
            "sql":{"records_file_bytes":0,"records_allocated_bytes":0,"log_limit_bytes":16384},
            "volume":null,
            "worker":null
        })
    );
    for (project, id, token, code) in [
        ("alpha", "reader", READER, "forbidden"),
        ("alpha", "writer", WRITER, "forbidden"),
        ("alpha", "expired", EXPIRED, "forbidden"),
        ("beta", "admin", ADMIN, "unauthorized"),
    ] {
        assert_eq!(
            fixture.send(&server, project, id, token, operation.clone()),
            error(code)
        );
    }
    assert!(!alpha.join("data/store.lock").exists());
    assert!(!alpha.join("sql/store.lock").exists());

    for op in [
        json!({"op":"kv_put","key":"metered","value_hex":"abcd"}),
        json!({"op":"sql","statement":"CREATE TABLE numbers (id INT PRIMARY KEY)"}),
        json!({"op":"sql","statement":"INSERT INTO numbers VALUES (99)"}),
    ] {
        assert_eq!(
            fixture.send(&server, "alpha", "admin", ADMIN, op)["ok"],
            true
        );
    }
    let measured = usage();
    for store in ["data", "sql"] {
        let actual = fs::metadata(alpha.join(store).join("records.log")).unwrap();
        assert!(actual.len() > 0);
        assert_eq!(
            measured["result"][store]["records_file_bytes"],
            actual.len()
        );
        assert_eq!(
            measured["result"][store]["records_allocated_bytes"],
            actual.blocks() * 512
        );
    }
    wait_for_store_release(&alpha.join("data/store.lock"));
    assert_eq!(storage(), "closed");
    assert_eq!(usage(), measured);
    assert_eq!(storage(), "closed");

    let log = alpha.join("data/records.log");
    let backup = alpha.join("data/saved.log");
    fs::rename(&log, &backup).unwrap();
    assert_eq!(usage(), error("unavailable"));
    fs::hard_link(beta.join("data/records.log"), &log).unwrap();
    assert_eq!(usage(), error("unavailable"));
    fs::remove_file(&log).unwrap();
    fs::rename(&backup, &log).unwrap();

    fs::rename(alpha.join("data"), alpha.join("saved")).unwrap();
    symlink(beta.join("data"), alpha.join("data")).unwrap();
    assert_eq!(usage(), error("unavailable"));
    fs::remove_file(alpha.join("data")).unwrap();
    fs::DirBuilder::new()
        .mode(0o700)
        .create(alpha.join("data"))
        .unwrap();
    assert_eq!(usage(), error("unavailable"));
    fs::remove_dir(alpha.join("data")).unwrap();
    fs::rename(alpha.join("saved"), alpha.join("data")).unwrap();
    assert_eq!(usage(), measured);
    assert_eq!(storage(), "closed");
    assert_eq!(
        fixture.send(&server, "beta", "admin", OTHER, operation)["ok"],
        true
    );
}

#[test]
fn atomic_put_ack_survives_immediate_process_loss_in_both_profiles() {
    use std::os::unix::process::ExitStatusExt;
    for economy in [false, true] {
        let fixture = Fixture::new();
        let path = fixture.dir.path().join("server.json");
        let mut config: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        let alpha = &mut config["projects"][0];
        alpha["data_log_bytes"] = json!(8 << 20);
        if economy {
            alpha["economy_data_bytes"] = json!(64 << 20);
        }
        fs::write(path, config.to_string()).unwrap();
        let mut server = fixture.start();
        let keys: Vec<_> = (0..64).map(|i| format!("ack/{i}")).collect();
        let values: Vec<_> = (0..64).map(|i| format!("{i:02x}00ff")).collect();
        let entries: Vec<_> = keys
            .iter()
            .zip(&values)
            .map(|(key, value)| json!({"key":key,"value_hex":value}))
            .collect();
        let ack = fixture.send(
            &server,
            "alpha",
            "admin",
            ADMIN,
            json!({"op":"kv_put_many","entries":entries}),
        );
        server.child.kill().unwrap();
        assert_eq!(server.child.wait().unwrap().signal(), Some(9));
        assert_eq!(ack, json!({"ok":true,"result":null}));
        let reopened = fixture.start();
        assert_eq!(
            fixture.send(
                &reopened,
                "alpha",
                "admin",
                ADMIN,
                json!({"op":"kv_get_many","keys":keys})
            ),
            json!({"ok":true,"result":values})
        );
    }
}

#[test]
fn only_authorized_operations_wake_projects_and_idle_stores_reopen() {
    use fs2::FileExt;

    let fixture = Fixture::new();
    let root = fixture.dir.path();
    let path = root.join("server.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    config["max_total_wake_weight"] = 3.into();
    config["projects"][0]["idle_timeout_ms"] = 500.into();
    config["projects"][0]["wake_weight"] = 3.into();
    config["projects"][0]["credentials"][1]["scope"] = json!({"sql_tables":{"visible":"read"}});
    config["projects"][1]["idle_timeout_ms"] = Value::Null;
    fs::write(&path, config.to_string()).unwrap();

    let server = fixture.start();
    let alpha_lock = root.join("projects/alpha/data/store.lock");
    let beta_lock = root.join("projects/beta/data/store.lock");
    let get = json!({"op":"kv_get","key":"durable"});
    let put = json!({"op":"kv_put","key":"durable","value_hex":"abcd"});

    assert!(!alpha_lock.exists());
    assert!(beta_lock.exists());
    let status = fixture.send(
        &server,
        "alpha",
        "admin",
        ADMIN,
        json!({"op":"project_status"}),
    );
    assert_eq!(status["result"]["wake_weight"], 3);
    assert_eq!(status["result"]["storage"], "closed");
    assert_eq!(
        fixture.send(&server, "alpha", "admin", OTHER, get.clone()),
        error("unauthorized")
    );
    assert_eq!(
        fixture.send(&server, "alpha", "reader", READER, put.clone()),
        error("forbidden")
    );
    assert_eq!(
        fixture.send(
            &server,
            "alpha",
            "reader",
            READER,
            json!({"op":"sql","statement":"CREATE TABLE protected (id INT PRIMARY KEY)"})
        ),
        error("forbidden")
    );
    assert_eq!(
        fixture.send(
            &server,
            "alpha",
            "reader",
            READER,
            json!({"op":"sql","statement":"SELECT id FROM protected"})
        ),
        error("forbidden")
    );
    assert!(!alpha_lock.exists());

    assert_eq!(
        fixture.send(&server, "alpha", "admin", ADMIN, put)["ok"],
        true
    );
    assert_eq!(
        fixture.send(
            &server,
            "alpha",
            "admin",
            ADMIN,
            json!({"op":"sql","statement":"CREATE TABLE numbers (id INT PRIMARY KEY)"})
        )["ok"],
        true
    );
    assert_eq!(
        fixture.send(
            &server,
            "alpha",
            "admin",
            ADMIN,
            json!({"op":"sql","statement":"INSERT INTO numbers VALUES (99)"})
        )["ok"],
        true
    );
    wait_for_store_release(&alpha_lock);
    assert!(
        fs::File::open(beta_lock)
            .unwrap()
            .try_lock_exclusive()
            .is_err()
    );

    assert_eq!(
        fixture.send(&server, "alpha", "admin", ADMIN, get.clone())["result"],
        "abcd"
    );
    assert_eq!(
        fixture.send(
            &server,
            "alpha",
            "admin",
            ADMIN,
            json!({"op":"sql","statement":"SELECT id FROM numbers"})
        )["result"]["rows"],
        json!([[99]])
    );
    wait_for_store_release(&alpha_lock);

    fs::remove_file(root.join("projects/alpha/data/records.log")).unwrap();
    assert_eq!(
        fixture.send(&server, "alpha", "admin", ADMIN, get.clone()),
        error("unavailable")
    );
    assert!(!root.join("projects/alpha/data/records.log").exists());
    assert!(
        fixture.send(&server, "beta", "admin", OTHER, get)["ok"]
            .as_bool()
            .unwrap()
    );
}

#[test]
fn single_project_mode_rejects_multi_project_configuration_before_opening_stores() {
    let fixture = Fixture::new();
    let root = fixture.dir.path();
    let result = Command::new(env!("CARGO_BIN_EXE_emda-server"))
        .arg("--single-project")
        .arg(root.join("server.json"))
        .output()
        .unwrap();
    assert!(!result.status.success());
    assert!(
        String::from_utf8_lossy(&result.stderr).contains("requires exactly one configured project")
    );
    assert!(!root.join("projects/alpha").exists());
}

#[cfg(any(target_os = "linux", target_os = "macos"))]
#[test]
fn shared_worker_request_cpu_is_scoped_to_admitted_work() {
    let fixture = Fixture::new();
    let path = fixture.dir.path().join("server.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    for project in config["projects"].as_array_mut().unwrap() {
        project["measure_request_cpu"] = true.into();
    }
    fs::write(path, config.to_string()).unwrap();
    let server = fixture.start();
    let usage = |project, token| {
        let reply = fixture.send(
            &server,
            project,
            "admin",
            token,
            json!({"op":"project_usage"}),
        );
        assert_eq!(reply["ok"], true);
        assert_eq!(reply["result"]["worker"], Value::Null);
        reply["result"]["request_cpu"].clone()
    };
    let empty = json!({"cpu_microseconds":0,"sampled_requests":0});
    assert_eq!(usage("alpha", ADMIN), empty);
    assert_eq!(usage("beta", OTHER), empty);
    for _ in 0..16 {
        assert_eq!(
            fixture.send(
                &server,
                "alpha",
                "admin",
                ADMIN,
                json!({"op":"kv_get","key":"cpu"})
            )["ok"],
            true
        );
    }
    assert_eq!(
        fixture.send(
            &server,
            "alpha",
            "reader",
            READER,
            json!({"op":"project_usage"})
        ),
        error("forbidden")
    );
    assert_eq!(
        fixture.send(
            &server,
            "beta",
            "admin",
            ADMIN,
            json!({"op":"kv_get","key":"cpu"})
        ),
        error("unauthorized")
    );
    let measured = usage("alpha", ADMIN);
    assert_eq!(measured["sampled_requests"], 16);
    assert!(measured["cpu_microseconds"].as_u64().unwrap() > 0);
    assert_eq!(usage("alpha", ADMIN), measured);
    assert_eq!(usage("beta", OTHER), empty);
}

#[cfg(any(target_os = "linux", target_os = "macos"))]
#[test]
fn single_project_usage_reports_worker_cpu_and_memory() {
    let fixture = Fixture::new();
    let root = fixture.dir.path();
    let path = root.join("server.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    config["projects"].as_array_mut().unwrap().truncate(1);
    config["projects"][0]["idle_timeout_ms"] = 200.into();
    fs::write(&path, config.to_string()).unwrap();
    let server = Fixture::wait_ready(
        Command::new(env!("CARGO_BIN_EXE_emda-server"))
            .arg("--single-project")
            .arg(&path)
            .stdout(Stdio::piped())
            .spawn()
            .unwrap(),
    );
    let usage = || {
        let reply = fixture.send(
            &server,
            "alpha",
            "admin",
            ADMIN,
            json!({"op":"project_usage"}),
        );
        assert_eq!(reply["ok"], true);
        reply["result"]["worker"].clone()
    };
    let cpu = |sample: &Value, field: &str| sample[field].as_u64().unwrap();
    let log_lock = root.join("projects/alpha/data/store.lock");
    let initial = usage();
    assert!(initial["resident_bytes"].as_u64().unwrap() > 1_000_000);
    assert!(initial["peak_resident_bytes"].as_u64().unwrap() > 1_000_000);
    assert!(!log_lock.exists());
    assert_eq!(
        fixture.send(
            &server,
            "alpha",
            "reader",
            READER,
            json!({"op":"project_usage"})
        ),
        error("forbidden")
    );
    for _ in 0..16 {
        assert_eq!(
            fixture.send(
                &server,
                "alpha",
                "admin",
                ADMIN,
                json!({"op":"kv_get","key":"cpu"})
            )["ok"],
            true
        );
    }
    wait_for_store_release(&log_lock);
    let after = usage();
    let user = "user_cpu_microseconds";
    let system = "system_cpu_microseconds";
    assert!(cpu(&after, user) >= cpu(&initial, user));
    assert!(cpu(&after, system) >= cpu(&initial, system));
    assert!(cpu(&after, user) + cpu(&after, system) > cpu(&initial, user) + cpu(&initial, system));
    assert!(
        after["peak_resident_bytes"].as_u64().unwrap()
            >= initial["peak_resident_bytes"].as_u64().unwrap()
    );
    let status = fixture.send(
        &server,
        "alpha",
        "admin",
        ADMIN,
        json!({"op":"project_status"}),
    );
    assert_eq!(status["result"]["storage"], "closed");
}

#[test]
fn kv_reshard_publishes_a_verified_encrypted_layout_after_offline_copy() {
    use database_engine::kv_shard::{self, KvShard};
    use database_engine::remote::{Client, ClientOptions, Operation, ShardedKv, kv_shard_index};
    use database_engine::{Store, StoreRecoveryLimits};
    use std::os::unix::fs::{DirBuilderExt, PermissionsExt};

    let fixture = Fixture::new();
    let root = fixture.dir.path();
    let old_key = [17; 32];
    let new_key = [29; 32];
    let old_key_file = root.join("old.key");
    let new_key_file = root.join("new.key");
    for (path, key) in [(&old_key_file, old_key), (&new_key_file, new_key)] {
        fs::write(path, key).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
    }
    let open = |path: &Path, key: &[u8; 32]| {
        Store::open_encrypted_with_limits(path, key, StoreRecoveryLimits::default()).unwrap()
    };
    let sources: Vec<_> = (0..2)
        .map(|index| {
            let path = root.join(format!("old-{index}"));
            for dir in [&path, &path.join("data"), &path.join("sql")] {
                fs::DirBuilder::new().mode(0o700).create(dir).unwrap();
            }
            let mut data = open(&path.join("data"), &old_key);
            let mut sql = open(&path.join("sql"), &old_key);
            let shard = KvShard {
                layout: "layout-old".into(),
                index,
                count: 2,
            };
            kv_shard::bind(&mut data, &mut sql, Some(&shard)).unwrap();
            path
        })
        .collect();
    let keys = [
        ("alpha", b"first".as_slice()),
        ("çığ", b"second"),
        ("🌱", b"third"),
    ];
    for (key, value) in keys {
        let owner = kv_shard_index(key, 2).unwrap();
        let data = open(&sources[usize::from(owner)].join("data"), &old_key);
        data.put(format!("K{key}").as_bytes(), value).unwrap();
    }
    let known_owner = usize::from(kv_shard_index("alpha", 2).unwrap());
    let known_other = 1 - known_owner;
    let wrong_store = sources[known_other].join("data");
    open(&wrong_store, &old_key)
        .put(b"Kalpha", b"misplaced")
        .unwrap();

    let plan_path = root.join("reshard.json");
    let target = root.join("replacement");
    let plan = json!({
        "sources": sources.iter().map(|path| {
            json!({"project_dir": path, "store_key_file": old_key_file})
        }).collect::<Vec<_>>(),
        "options": {
            "source_layout": "layout-old",
            "destination_layout": "layout-new",
            "destination_shards": 3,
            "max_log_bytes_per_shard": 65536,
            "max_live_keys_per_shard": 128,
        },
        "destination_store_key_file": new_key_file,
    });
    let run = |plan: &Value, target: &Path| {
        fs::write(&plan_path, plan.to_string()).unwrap();
        Command::new(env!("CARGO_BIN_EXE_emda-server"))
            .arg("kv-reshard")
            .arg(&plan_path)
            .arg(target)
            .output()
            .unwrap()
    };
    let mut plain = plan.clone();
    plain["destination_store_key_file"] = Value::Null;
    assert!(!run(&plain, &target).status.success());
    assert!(!target.exists());
    assert!(!run(&plan, &sources[0].join("nested")).status.success());

    let failed = run(&plan, &target);
    assert!(!failed.status.success());
    assert!(String::from_utf8_lossy(&failed.stderr).contains("key belongs to another shard"));
    assert!(!target.exists());
    open(&wrong_store, &old_key).delete(b"Kalpha").unwrap();

    let live = open(&sources[0].join("data"), &old_key);
    assert!(!run(&plan, &target).status.success());
    assert!(!target.exists());
    drop(live);

    let output = run(&plan, &target);
    assert!(output.status.success(), "{output:?}");
    assert_eq!(
        serde_json::from_slice::<Value>(&output.stdout).unwrap(),
        json!({"layout":"layout-new", "shards":3, "keys":3})
    );
    assert!(!run(&plan, &target).status.success());
    for (key, value) in keys {
        let owner = kv_shard_index(key, 3).unwrap();
        let path = target.join(format!("shard-{owner:03}"));
        let mut data = open(&path.join("data"), &new_key);
        let mut sql = open(&path.join("sql"), &new_key);
        let shard = KvShard {
            layout: "layout-new".into(),
            index: owner,
            count: 3,
        };
        kv_shard::bind(&mut data, &mut sql, Some(&shard)).unwrap();
        assert_eq!(
            data.get(format!("K{key}").as_bytes()).unwrap().as_deref(),
            Some(value)
        );
    }
    let old = open(&sources[known_owner].join("data"), &old_key);
    assert_eq!(
        old.get(b"Kalpha").unwrap().as_deref(),
        Some(b"first".as_slice())
    );

    let config_file = root.join("server.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&config_file).unwrap()).unwrap();
    let tokens = [ADMIN, READER, WRITER];
    config["data_root"] = json!(target);
    config["projects"] = json!(
        tokens
            .iter()
            .enumerate()
            .map(|(index, token)| json!({
                "id": format!("shard-{index:03}"),
                "data_log_bytes": 65536, "sql_log_bytes": 65536,
                "max_live_keys_per_store": 128, "max_in_flight": 1,
                "store_key_file": new_key_file,
                "kv_shard": {"layout": "layout-new", "index": index, "count": 3},
                "credentials": [credential("admin", token, "admin", u64::MAX)]
            }))
            .collect::<Vec<_>>()
    );
    fs::write(config_file, config.to_string()).unwrap();
    let server = fixture.start();
    let clients = tokens
        .iter()
        .enumerate()
        .map(|(index, token)| {
            Client::with_ca_pem(
                ClientOptions {
                    address: server.addr,
                    server_name: "localhost".into(),
                    project: format!("shard-{index:03}"),
                    credential: "admin".into(),
                    token: (*token).into(),
                    timeout: Duration::from_secs(3),
                },
                root.join("cert.pem"),
            )
            .unwrap()
        })
        .collect();
    let sharded = ShardedKv::new("layout-new".into(), clients).unwrap();
    for (key, value) in keys {
        assert_eq!(
            sharded.request(&Operation::KvGet { key }).unwrap(),
            hex_bytes(value)
        );
    }
}

#[test]
fn kv_reshard_checkpoints_catches_up_and_fences_sources_before_cutover() {
    use database_engine::kv_shard::{self, KvShard};
    use database_engine::remote::{Client, ClientOptions, Operation, ShardedKv, kv_shard_index};
    use database_engine::{
        BatchOperation, Store, StoreRecoveryLimits, capture_encrypted_project_checkpoint,
        encrypted_project_checkpoint_offsets,
    };
    use std::os::unix::fs::{DirBuilderExt, PermissionsExt};

    let root = tempfile::tempdir().unwrap();
    let root = root.path();
    fs::set_permissions(root, fs::Permissions::from_mode(0o700)).unwrap();
    let live_key = [8; 32];
    let target_key = [9; 32];
    let target_key_path = root.join("target.key");
    let live_key_path = root.join("live.key");
    let write_key = |path: &Path, key| {
        fs::write(path, key).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
    };
    write_key(&target_key_path, target_key);
    write_key(&live_key_path, live_key);
    let open = |path: &Path, key: &[u8; 32]| {
        Store::open_encrypted_with_limits(path, key, StoreRecoveryLimits::default()).unwrap()
    };
    let mut live = Vec::new();
    let mut sources = Vec::new();
    let mut advances = Vec::new();
    let mut cutover_sources = Vec::new();
    let mut boundaries = Vec::new();
    let mut head_boundaries = Vec::new();
    for index in 0..2 {
        let path = root.join(format!("live-{index}"));
        let checkpoint = root.join(format!("checkpoint-{index}"));
        let head = root.join(format!("head-{index}"));
        for dir in [
            &path,
            &path.join("data"),
            &path.join("sql"),
            &checkpoint,
            &head,
        ] {
            fs::DirBuilder::new().mode(0o700).create(dir).unwrap();
        }
        let mut data = open(&path.join("data"), &live_key);
        let mut sql = open(&path.join("sql"), &live_key);
        kv_shard::bind(
            &mut data,
            &mut sql,
            Some(&KvShard {
                layout: "events-old".into(),
                index,
                count: 2,
            }),
        )
        .unwrap();
        let mut names = (0..)
            .map(|n| format!("shard-{index}-event-{n}"))
            .filter(|name| kv_shard_index(name, 2) == Some(index));
        let name = names.next().unwrap();
        let later = names.next().unwrap();
        let removed = names.next().unwrap();
        let raw = format!("K{name}");
        let later_raw = format!("K{later}");
        let removed_raw = format!("K{removed}");
        data.put(raw.as_bytes(), b"at checkpoint").unwrap();
        data.put(removed_raw.as_bytes(), b"delete me").unwrap();
        let archive_key = [20 + index as u8; 32];
        let archive_key_path = root.join(format!("archive-{index}.key"));
        write_key(&archive_key_path, archive_key);
        let manifest =
            capture_encrypted_project_checkpoint(&data, &sql, &archive_key, 65_536).unwrap();
        fs::write(checkpoint.join("manifest"), manifest).unwrap();
        let [data_log_bytes, sql_log_bytes] =
            encrypted_project_checkpoint_offsets(&checkpoint, &archive_key).unwrap();
        boundaries.push(json!({
            "index": index, "data_log_bytes": data_log_bytes, "sql_log_bytes": sql_log_bytes,
            "manifest_sha256": format!("{:x}", Sha256::digest(manifest)),
        }));
        data.write_batch(&[
            BatchOperation::Put {
                key: raw.as_bytes(),
                value: b"newer value",
            },
            BatchOperation::Delete {
                key: removed_raw.as_bytes(),
            },
            BatchOperation::Put {
                key: later_raw.as_bytes(),
                value: b"new key",
            },
        ])
        .unwrap();
        let manifest =
            capture_encrypted_project_checkpoint(&data, &sql, &archive_key, 65_536).unwrap();
        fs::write(head.join("manifest"), manifest).unwrap();
        let [data_log_bytes, sql_log_bytes] =
            encrypted_project_checkpoint_offsets(&head, &archive_key).unwrap();
        head_boundaries.push(json!({
            "index": index, "data_log_bytes": data_log_bytes, "sql_log_bytes": sql_log_bytes,
            "manifest_sha256": format!("{:x}", Sha256::digest(manifest)),
        }));
        data.put(raw.as_bytes(), b"after head").unwrap();
        data.backup_encrypted_detailed(
            checkpoint.join("data.emda"),
            &archive_key,
            Default::default(),
        )
        .unwrap();
        sql.backup_encrypted_detailed(
            checkpoint.join("sql.emda"),
            &archive_key,
            Default::default(),
        )
        .unwrap();
        for member in ["data.emda", "sql.emda"] {
            fs::copy(checkpoint.join(member), head.join(member)).unwrap();
        }
        sources.push(json!({
            "checkpoint_directory": checkpoint,
            "archive_key_file": archive_key_path,
        }));
        advances.push(json!({
            "index": index,
            "base_checkpoint_directory": checkpoint,
            "checkpoint_directory": head,
            "archive_key_file": archive_key_path,
        }));
        cutover_sources.push(json!({
            "index": index, "project_dir": path, "store_key_file": live_key_path,
            "archive_key_file": archive_key_path,
        }));
        live.push((data, sql, name, later, removed));
    }
    sources.reverse();
    let plan = json!({
        "sources": sources,
        "options": {
            "source_layout": "events-old", "destination_layout": "events-new",
            "destination_shards": 3, "max_log_bytes_per_shard": 65_536,
            "max_live_keys_per_shard": 128,
        },
        "destination_store_key_file": target_key_path,
        "max_scan_bytes_per_store": 262_144,
    });
    let plan_path = root.join("plan.json");
    let target = root.join("replacement");
    let run = |plan: &Value| {
        fs::write(&plan_path, plan.to_string()).unwrap();
        Command::new(env!("CARGO_BIN_EXE_emda-server"))
            .arg("kv-reshard-checkpoints")
            .arg(&plan_path)
            .arg(&target)
            .output()
            .unwrap()
    };
    let mut limited = plan.clone();
    limited["max_scan_bytes_per_store"] = json!(1);
    assert!(!run(&limited).status.success());
    assert!(!target.exists());
    let mut duplicate = plan.clone();
    duplicate["sources"][0] = duplicate["sources"][1].clone();
    assert!(!run(&duplicate).status.success());
    assert!(!target.exists());

    let manifest_path = root.join("checkpoint-0/manifest");
    let manifest = fs::read(&manifest_path).unwrap();
    let mut corrupt = manifest.clone();
    *corrupt.last_mut().unwrap() ^= 1;
    fs::write(&manifest_path, corrupt).unwrap();
    let failed = run(&plan);
    assert!(!failed.status.success());
    assert!(String::from_utf8_lossy(&failed.stderr).contains("manifest authentication failed"));
    assert!(!target.exists());
    fs::write(&manifest_path, manifest).unwrap();

    let result = run(&plan);
    assert!(result.status.success(), "{result:?}");
    assert_eq!(
        serde_json::from_slice::<Value>(&result.stdout).unwrap(),
        json!({"layout": "events-new", "shards": 3, "keys": 4}),
    );
    let proof: Value =
        serde_json::from_slice(&fs::read(target.join("reshard-checkpoints.json")).unwrap())
            .unwrap();
    assert_eq!(proof["version"], 2);
    assert_eq!(proof["sources"], json!(boundaries));
    assert_eq!(proof["target_sha256"].as_array().unwrap().len(), 3);
    assert_eq!(proof["mac"].as_array().unwrap().len(), 32);
    let read = |layout: &Path, name: &str| {
        let owner = kv_shard_index(name, 3).unwrap();
        let store = open(&layout.join(format!("shard-{owner:03}/data")), &target_key);
        store.get(format!("K{name}").as_bytes()).unwrap()
    };
    for (_, _, name, later, removed) in &live {
        assert_eq!(read(&target, name).unwrap(), b"at checkpoint");
        assert_eq!(read(&target, removed).unwrap(), b"delete me");
        assert!(read(&target, later).is_none());
    }
    assert!(!run(&plan).status.success());

    let fixture = Fixture::new();
    let config_path = fixture.dir.path().join("server.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&config_path).unwrap()).unwrap();
    config["data_root"] = json!(target);
    fs::write(&config_path, config.to_string()).unwrap();
    let failed = Command::new(env!("CARGO_BIN_EXE_emda-server"))
        .arg(&config_path)
        .output()
        .unwrap();
    assert!(!failed.status.success());
    assert!(String::from_utf8_lossy(&failed.stderr).contains("pending fenced cutover"));

    advances.reverse();
    let advance = json!({
        "base_layout_directory": target, "sources": advances,
        "options": plan["options"], "destination_store_key_file": target_key_path,
        "max_scan_bytes_per_store": 262_144,
    });
    let run_advance = |plan: &Value, path: &Path| {
        fs::write(&plan_path, plan.to_string()).unwrap();
        Command::new(env!("CARGO_BIN_EXE_emda-server"))
            .arg("kv-reshard-catch-up")
            .arg(&plan_path)
            .arg(path)
            .output()
            .unwrap()
    };
    let next = root.join("advanced");
    let mut wrong_base = advance.clone();
    wrong_base["sources"][0]["base_checkpoint_directory"] =
        wrong_base["sources"][0]["checkpoint_directory"].clone();
    let failed = run_advance(&wrong_base, &next);
    assert!(!failed.status.success(), "{failed:?}");
    assert!(
        String::from_utf8_lossy(&failed.stderr).contains("sealed source boundary"),
        "{failed:?}"
    );
    assert!(!next.exists());

    let result = run_advance(&advance, &next);
    assert!(result.status.success(), "{result:?}");
    assert_eq!(
        serde_json::from_slice::<Value>(&result.stdout).unwrap(),
        json!({"layout": "events-new", "shards": 3, "changes": 6})
    );
    for (data, _, name, later, removed) in &live {
        assert_eq!(read(&target, name).unwrap(), b"at checkpoint");
        assert_eq!(read(&next, name).unwrap(), b"newer value");
        assert_eq!(read(&next, later).unwrap(), b"new key");
        assert!(read(&next, removed).is_none());
        let raw = format!("K{name}");
        assert_eq!(data.get(raw.as_bytes()).unwrap().unwrap(), b"after head");
        data.put(raw.as_bytes(), b"still writable").unwrap();
    }
    let proof: Value =
        serde_json::from_slice(&fs::read(next.join("reshard-checkpoints.json")).unwrap()).unwrap();
    assert_eq!(proof["sources"], json!(head_boundaries));
    assert!(!run_advance(&advance, &next).status.success());

    let retry = root.join("retry");
    let mut same = advance.clone();
    same["base_layout_directory"] = json!(next);
    for source in same["sources"].as_array_mut().unwrap() {
        source["base_checkpoint_directory"] = source["checkpoint_directory"].clone();
    }
    let result = run_advance(&same, &retry);
    assert!(result.status.success(), "{result:?}");
    assert_eq!(
        serde_json::from_slice::<Value>(&result.stdout).unwrap()["changes"],
        0
    );

    let (_, _, name, _, _) = &live[0];
    let owner = kv_shard_index(name, 3).unwrap();
    open(&target.join(format!("shard-{owner:03}/data")), &target_key)
        .put(
            format!("K{name}").as_bytes(),
            b"changed outside the migration",
        )
        .unwrap();
    let rejected = root.join("rejected");
    let failed = run_advance(&advance, &rejected);
    assert!(!failed.status.success(), "{failed:?}");
    assert!(
        String::from_utf8_lossy(&failed.stderr).contains("base shard changed"),
        "{failed:?}"
    );
    assert!(!rejected.exists());

    let mut cutover = json!({
        "prepared_layout_directory": next, "sources": cutover_sources,
        "options": plan["options"], "destination_store_key_file": target_key_path,
    });
    let run_cutover = |plan: &Value, path: &Path| {
        fs::write(&plan_path, plan.to_string()).unwrap();
        Command::new(env!("CARGO_BIN_EXE_emda-server"))
            .arg("kv-reshard-cutover")
            .arg(&plan_path)
            .arg(path)
            .output()
            .unwrap()
    };
    let serving = root.join("serving");
    let failed = run_cutover(&cutover, &serving);
    assert!(!failed.status.success(), "{failed:?}");
    assert!(!serving.exists());

    let mut final_advance = same;
    let mut keys = Vec::new();
    for (index, (data, sql, name, later, removed)) in live.into_iter().enumerate() {
        let head = root.join(format!("final-{index}"));
        fs::DirBuilder::new().mode(0o700).create(&head).unwrap();
        let archive_key = [20 + index as u8; 32];
        let manifest =
            capture_encrypted_project_checkpoint(&data, &sql, &archive_key, 65_536).unwrap();
        fs::write(head.join("manifest"), manifest).unwrap();
        for (member, store) in [("data", &data), ("sql", &sql)] {
            store
                .backup_encrypted_detailed(
                    head.join(format!("{member}.emda")),
                    &archive_key,
                    Default::default(),
                )
                .unwrap();
        }
        final_advance["sources"][1 - index]["checkpoint_directory"] = json!(head);
        keys.push((name, later, removed));
    }
    let failed = run_cutover(&cutover, &serving);
    assert!(!failed.status.success(), "{failed:?}");
    assert!(
        String::from_utf8_lossy(&failed.stderr).contains("final acknowledged source"),
        "{failed:?}"
    );
    assert!(!serving.exists());

    let final_layout = root.join("final-layout");
    let result = run_advance(&final_advance, &final_layout);
    assert!(result.status.success(), "{result:?}");
    cutover["prepared_layout_directory"] = json!(final_layout);
    let result = run_cutover(&cutover, &serving);
    assert!(result.status.success(), "{result:?}");
    assert_eq!(
        serde_json::from_slice::<Value>(&result.stdout).unwrap(),
        json!({"layout":"events-new", "shards":3, "status":"cutover"})
    );
    assert!(run_cutover(&cutover, &serving).status.success());
    let other_path = root.join("another-serving-layout");
    assert!(!run_cutover(&cutover, &other_path).status.success());
    assert!(!other_path.exists());

    let token = |index: u16| [ADMIN, READER, WRITER][usize::from(index)];
    let project = |id: String, layout: &str, index: u16, count: u16, key: &Path| {
        json!({
            "id": id, "data_log_bytes": 65536, "sql_log_bytes": 65536, "max_live_keys_per_store": 128,
            "max_in_flight": 1, "store_key_file": key,
            "kv_shard": { "layout": layout, "index": index, "count": count },
            "credentials": [credential("admin", token(index), "admin", u64::MAX)],
        })
    };
    config["data_root"] = json!(root);
    config["projects"] = json!([project("live-0".into(), "events-old", 0, 2, &live_key_path)]);
    fs::write(&config_path, config.to_string()).unwrap();
    let failed = Command::new(env!("CARGO_BIN_EXE_emda-server"))
        .arg(&config_path)
        .output()
        .unwrap();
    assert!(!failed.status.success(), "{failed:?}");
    assert!(
        String::from_utf8_lossy(&failed.stderr).contains("retired_by"),
        "{failed:?}"
    );

    config["data_root"] = json!(serving);
    config["projects"] = json!(
        (0..3)
            .map(|index| {
                project(
                    format!("shard-{index:03}"),
                    "events-new",
                    index,
                    3,
                    &target_key_path,
                )
            })
            .collect::<Vec<_>>()
    );
    fs::write(&config_path, config.to_string()).unwrap();
    let server = fixture.start();
    let clients = (0..3)
        .map(|index| {
            Client::with_ca_pem(
                ClientOptions {
                    address: server.addr,
                    server_name: "localhost".into(),
                    project: format!("shard-{index:03}"),
                    credential: "admin".into(),
                    token: token(index).into(),
                    timeout: Duration::from_secs(3),
                },
                fixture.dir.path().join("cert.pem"),
            )
            .unwrap()
        })
        .collect();
    let route = ShardedKv::new("events-new".into(), clients).unwrap();
    let get = |key: &str| route.request(&Operation::KvGet { key }).unwrap();
    for (name, later, removed) in &keys {
        for (name, value) in [(name, b"still writable".as_slice()), (later, b"new key")] {
            assert_eq!(get(name), hex_bytes(value));
        }
        assert!(get(removed).is_null());
    }
    let name = &keys[0].0;
    route
        .request(&Operation::kv_put(name, &[0xab, 0xcd]).unwrap())
        .unwrap();
    assert!(run_cutover(&cutover, &serving).status.success());
    assert_eq!(get(name), "abcd");
}

#[test]
fn ingress_adopts_a_complete_kv_layout_and_keeps_it_across_restart() {
    use database_engine::remote::{
        Client, ClientOptions, Error, Operation, ShardedKv, kv_shard_index,
    };
    use std::net::Shutdown;
    use std::os::unix::fs::PermissionsExt;
    use std::os::unix::net::{UnixListener, UnixStream};
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::thread::{self, JoinHandle};
    use std::time::Instant;

    struct Relay {
        path: PathBuf,
        stop: Arc<AtomicBool>,
        thread: Option<JoinHandle<()>>,
    }
    impl Relay {
        fn start(path: PathBuf, target: SocketAddr) -> Self {
            let listener = UnixListener::bind(&path).unwrap();
            let stop = Arc::new(AtomicBool::new(false));
            let flag = Arc::clone(&stop);
            let thread = thread::spawn(move || {
                for stream in listener.incoming() {
                    if flag.load(Ordering::Acquire) {
                        break;
                    }
                    let Ok(mut unix) = stream else { break };
                    let mut tcp = TcpStream::connect(target).unwrap();
                    let mut unix_read = unix.try_clone().unwrap();
                    let mut tcp_write = tcp.try_clone().unwrap();
                    thread::scope(|scope| {
                        scope.spawn(|| {
                            let _ = std::io::copy(&mut unix_read, &mut tcp_write);
                            let _ = tcp_write.shutdown(Shutdown::Write);
                        });
                        let _ = std::io::copy(&mut tcp, &mut unix);
                        let _ = unix.shutdown(Shutdown::Write);
                    });
                }
            });
            Self {
                path,
                stop,
                thread: Some(thread),
            }
        }
    }
    impl Drop for Relay {
        fn drop(&mut self) {
            self.stop.store(true, Ordering::Release);
            let _ = UnixStream::connect(&self.path);
            self.thread.take().unwrap().join().unwrap();
        }
    }

    let ingress = Fixture::new();
    let root = ingress.dir.path();
    let workers: Vec<_> = (0..5).map(|_| Fixture::new()).collect();
    let prior = "old-route";
    let successor = "new-route";
    let dirs: Vec<_> = (0..5)
        .map(|i| {
            let path = root.join(format!("{i}"));
            fs::create_dir(&path).unwrap();
            fs::set_permissions(&path, fs::Permissions::from_mode(0o700)).unwrap();
            path
        })
        .collect();
    let sockets: Vec<_> = dirs.iter().map(|dir| dir.join("s")).collect();
    let probe_key = root.join("probe.key");
    write_private_fixture(&probe_key, [1; 32]);
    let manifest_shards = |start: usize, end: usize| {
        (start..end)
            .map(|i| {
                json!({
                    "route":{"id":"alpha", "socket":sockets[i], "server_name":"localhost",
                             "ca_file":workers[i].dir.path().join("cert.pem")},
                    "probe_credential":"admin","probe_token_file":probe_key,
                })
            })
            .collect::<Vec<_>>()
    };
    let policy = root.join("credentials.json");
    write_private_fixture(
        &policy,
        json!({"projects":[{"id":"events","credentials":[
            credential("admin",ADMIN,"admin",u64::MAX),
            credential("reader",READER,"read",u64::MAX)
        ]}]})
        .to_string(),
    );
    let active = root.join("active.json");
    let candidate = root.join("candidate.json");
    let save = |path: &Path, value: &Value| {
        let candidate = path.with_extension("stage");
        write_private_fixture(&candidate, value.to_string());
        fs::rename(candidate, path).unwrap();
    };
    let initial = json!({"generation":0,"layout":prior,"shards":manifest_shards(0,2)});
    save(&active, &initial);
    let activated = root.join("activated");
    fs::create_dir(&activated).unwrap();
    fs::set_permissions(&activated, fs::Permissions::from_mode(0o700)).unwrap();
    write_private_fixture(&activated.join("reshard-cutover.receipt"), [90; 32]);
    let next = json!({"generation":1,"layout":successor,"previous_layout":prior,
        "activation":{"directory":activated,"id":"5a".repeat(32)},"shards":manifest_shards(2,5)});
    let ingress_config = root.join("ingress.json");
    save(
        &ingress_config,
        &json!({
            "bind":"127.0.0.1:0","tls_cert":root.join("cert.pem"),"tls_key":root.join("key.pem"),
            "max_connections":8,"timeout_ms":3000,"credentials_file":policy,"credentials_poll_ms":100,
            "projects":[],"kv_groups":[{"id":"events","active":active,"candidate":candidate}],
        }),
    );

    let running: Vec<_> = workers
        .iter()
        .enumerate()
        .map(|(i, worker)| {
            let config = worker.dir.path().join("server.json");
            let mut value: Value = serde_json::from_slice(&fs::read(&config).unwrap()).unwrap();
            value["projects"].as_array_mut().unwrap().truncate(1);
            let (layout, index, count) = if i < 2 {
                (prior, i, 2)
            } else {
                (successor, i - 2, 3)
            };
            value["projects"][0]["kv_shard"] = json!({"layout":layout,"index":index,"count":count});
            value["projects"][0]["credentials"][1]["role"] = json!("write");
            fs::write(config, value.to_string()).unwrap();
            worker.start()
        })
        .collect();
    let client = |fixture: &Fixture, address, project: &str| {
        Client::new(
            ClientOptions {
                address,
                server_name: "localhost".into(),
                project: project.into(),
                credential: "admin".into(),
                token: ADMIN.into(),
                timeout: Duration::from_secs(3),
            },
            fixture.tls.clone(),
        )
        .unwrap()
    };
    let direct = |layout: &str, start: usize, end: usize| {
        ShardedKv::new(
            layout.into(),
            (start..end)
                .map(|i| client(&workers[i], running[i].addr, "alpha"))
                .collect(),
        )
        .unwrap()
    };
    let keys: Vec<_> = (0..3)
        .map(|index| {
            (0..)
                .map(|n| format!("event-{n}"))
                .find(|name| kv_shard_index(name, 3) == Some(index))
                .unwrap()
        })
        .collect();
    for key in &keys {
        direct(prior, 0, 2)
            .request(&Operation::kv_put(key, b"old").unwrap())
            .unwrap();
        direct(successor, 2, 5)
            .request(&Operation::kv_put(key, b"new").unwrap())
            .unwrap();
    }
    let mut relays: Vec<_> = (0..4)
        .map(|i| Relay::start(sockets[i].clone(), running[i].addr))
        .collect();
    let run_ingress = || {
        Fixture::wait_ready(
            Command::new(env!("CARGO_BIN_EXE_emda-server"))
                .arg("harbor-ingress")
                .arg(&ingress_config)
                .stdout(Stdio::piped())
                .spawn()
                .unwrap(),
        )
    };
    let server = run_ingress();
    // Require hybrid agreement at the public edge, independently of the
    // worker policy. A TLS alert distinguishes refusal from a socket timeout.
    assert_handshake_refused(ingress.connection(&server, true));
    let mut hybrid = ingress.connection(&server, false);
    hybrid.conn.complete_io(&mut hybrid.sock).unwrap();
    assert_eq!(
        hybrid.conn.negotiated_key_exchange_group().unwrap().name(),
        NamedGroup::X25519MLKEM768
    );
    assert_eq!(
        hybrid.conn.negotiated_cipher_suite().unwrap().suite(),
        rustls::CipherSuite::TLS13_AES_256_GCM_SHA384
    );
    drop(hybrid);
    let logical = client(&ingress, server.addr, "events");
    let reader = Client::new(
        ClientOptions {
            address: server.addr,
            server_name: "localhost".into(),
            project: "events".into(),
            credential: "reader".into(),
            token: READER.into(),
            timeout: Duration::from_secs(3),
        },
        ingress.tls.clone(),
    )
    .unwrap();
    assert!(
        matches!(reader.request(&Operation::kv_put(&keys[0], b"forbidden").unwrap()),
        Err(Error::Server(code)) if code=="forbidden")
    );
    let read = |client: &Client, key: &str| client.request(&Operation::KvGet { key }).unwrap();
    // A successful read must never authorize the following mutation.
    let mut session = reader.open_session().unwrap();
    for key in &keys {
        assert_eq!(
            session.request(&Operation::KvGet { key }).unwrap(),
            "6f6c64"
        );
        assert!(matches!(
            session.request(&Operation::kv_put(key, b"forbidden").unwrap()),
            Err(Error::Server(code)) if code == "forbidden"
        ));
    }
    // The worker still accepts this credential. Revocation at ingress alone
    // must take effect even on an already negotiated client connection.
    save(
        &policy,
        &json!({"projects":[{"id":"events","credentials":[
            credential("admin",ADMIN,"admin",u64::MAX)
        ]}]}),
    );
    let until = Instant::now() + Duration::from_secs(5);
    loop {
        match session.request(&Operation::KvGet { key: &keys[0] }) {
            Err(Error::Server(code)) if code == "unauthorized" => break,
            Ok(value) => assert_eq!(value, "6f6c64"),
            other => panic!("unexpected session result after revocation: {other:?}"),
        }
        assert!(Instant::now() < until, "session ignored policy reload");
        thread::sleep(Duration::from_millis(25));
    }
    drop(session);
    let mut wrong = next.clone();
    wrong["activation"]["id"] = json!("00".repeat(32));
    save(&candidate, &wrong);
    thread::sleep(Duration::from_millis(1100));
    assert_eq!(read(&logical, &keys[0]), "6f6c64");
    save(&candidate, &next);
    thread::sleep(Duration::from_millis(1100));
    for key in &keys {
        assert_eq!(read(&logical, key), "6f6c64");
    }
    relays.push(Relay::start(sockets[4].clone(), running[4].addr));
    let deadline = Instant::now() + Duration::from_secs(6);
    while read(&logical, &keys[0]) == "6f6c64" {
        assert!(Instant::now() < deadline, "ingress never switched");
        thread::sleep(Duration::from_millis(30));
    }
    for key in &keys {
        assert_eq!(read(&logical, key), "6e6577");
    }
    let stale = ShardedKv::new(
        prior.into(),
        (0..2)
            .map(|_| client(&ingress, server.addr, "events"))
            .collect(),
    )
    .unwrap();
    assert!(
        matches!(stale.request(&Operation::kv_put(&keys[0],b"stale").unwrap()),
        Err(Error::Server(code)) if code=="wrong_shard")
    );
    logical
        .request(&Operation::kv_put(&keys[0], b"after").unwrap())
        .unwrap();
    assert_eq!(
        direct(successor, 2, 5)
            .request(&Operation::KvGet { key: &keys[0] })
            .unwrap(),
        "6166746572"
    );
    assert_eq!(
        direct(prior, 0, 2)
            .request(&Operation::KvGet { key: &keys[0] })
            .unwrap(),
        "6f6c64"
    );
    drop(server);
    save(&candidate, &initial);
    let server = run_ingress();
    assert_eq!(
        read(&client(&ingress, server.addr, "events"), &keys[0]),
        "6166746572"
    );
    drop(server);
    drop(relays);
}

#[test]
fn distributed_kv_activation_requires_every_retirement_for_one_destination() {
    use database_engine::kv_shard::FreezeReceipt;
    use database_engine::remote::{
        Client, ClientOptions, Error, Operation, ShardedKv, kv_shard_index,
    };
    use std::os::unix::fs::PermissionsExt;

    let target = Fixture::new();
    let sources = [Fixture::new(), Fixture::new()];
    let root = target.dir.path();
    let binary = env!("CARGO_BIN_EXE_emda-server");
    let transition = "47".repeat(32);
    let destination_key = root.join("store.key");
    let save_key = |path: &Path, bytes| {
        fs::write(path, [bytes; 32]).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
    };
    save_key(&destination_key, 18);
    let start_worker = |source: &Fixture| {
        let root = source.dir.path();
        Fixture::wait_ready(
            Command::new(binary)
                .arg("--replication")
                .arg(root.join("replication.json"))
                .arg(root.join("server.json"))
                .stdout(Stdio::piped())
                .spawn()
                .unwrap(),
        )
    };
    let client = |fixture: &Fixture, addr, project: String, token: &str| {
        Client::new(
            ClientOptions {
                address: addr,
                server_name: "localhost".into(),
                project,
                credential: "admin".into(),
                token: token.into(),
                timeout: Duration::from_secs(3),
            },
            fixture.tls.clone(),
        )
        .unwrap()
    };
    let options = json!({"source_layout":"from", "destination_layout":"to", "destination_shards":3,
                         "max_log_bytes_per_shard":65536, "max_live_keys_per_shard":128});
    let mut seeds = Vec::new();
    let mut attestations = Vec::new();
    let mut retire_plans = Vec::new();
    let mut keys = Vec::new();
    for (index, source) in sources.iter().enumerate() {
        let base = source.dir.path();
        let config_path = base.join("server.json");
        let mut config: Value = serde_json::from_slice(&fs::read(&config_path).unwrap()).unwrap();
        config["projects"].as_array_mut().unwrap().truncate(1);
        config["projects"][0]["kv_shard"] = json!({"layout":"from","index":index,"count":2});
        fs::write(config_path, config.to_string()).unwrap();
        let archive_key = base.join("archive.key");
        save_key(&archive_key, 20 + index as u8);
        let control = base.join("r");
        fs::create_dir(&control).unwrap();
        fs::set_permissions(&control, fs::Permissions::from_mode(0o700)).unwrap();
        fs::write(
            base.join("replication.json"),
            json!({
                "directory":control, "archive_key":archive_key, "max_file_bytes":8192,
                "max_scan_bytes":65536, "timeout_ms":3000, "allow_kv_freeze":true,
            })
            .to_string(),
        )
        .unwrap();
        let worker = start_worker(source);
        let name = (0..)
            .map(|n| format!("remote-{index}-{n}"))
            .find(|key| kv_shard_index(key, 2) == Some(index as u16))
            .unwrap();
        let route = ShardedKv::new(
            "from".into(),
            (0..2)
                .map(|_| client(source, worker.addr, "alpha".into(), ADMIN))
                .collect(),
        )
        .unwrap();
        route
            .request(&Operation::kv_put(&name, &[40 + index as u8]).unwrap())
            .unwrap();
        let frozen = Command::new(binary)
            .arg("replication-freeze")
            .arg(control.join("export.sock"))
            .arg(&transition)
            .output()
            .unwrap();
        assert!(frozen.status.success(), "{frozen:?}");
        let freeze_file = base.join("freeze.json");
        fs::write(&freeze_file, &frozen.stdout).unwrap();
        assert!(matches!(route.request(&Operation::KvDelete { key: &name }),
                         Err(Error::Server(error)) if error == "write_frozen"));
        drop(worker);
        let checkpoint = root.join(format!("source-{index}"));
        let project = base.join("projects/alpha");
        let backup = Command::new(binary)
            .arg("encrypted-project-backup")
            .args([&project, &checkpoint, &archive_key])
            .args(["65536", "262144"])
            .output()
            .unwrap();
        assert!(backup.status.success(), "{backup:?}");
        let captured: FreezeReceipt = serde_json::from_slice(&frozen.stdout).unwrap();
        assert_eq!(
            fs::read(checkpoint.join("manifest")).unwrap(),
            captured.checkpoint
        );
        seeds.push(json!({"checkpoint_directory":checkpoint,"archive_key_file":archive_key}));
        attestations.push(json!({"index":index,"project":"alpha","archive_key_file":archive_key,
                                 "freeze_receipt_file":freeze_file,
                                 "retirement_receipt_file":root.join(format!("retired-{index}.json"))}));
        retire_plans.push(
            json!({"project":"alpha","options":options,"freeze_receipt_file":freeze_file,
            "source":{"index":index,"project_dir":project,"archive_key_file":archive_key}}),
        );
        keys.push(name);
    }

    let prepared = root.join("prepared");
    let serving = root.join("serving");
    let run = |command: &str, plan: &Value, dest: Option<&Path>| {
        let plan_file = root.join("migration.json");
        fs::write(&plan_file, plan.to_string()).unwrap();
        Command::new(binary)
            .arg(command)
            .arg(plan_file)
            .args(dest)
            .output()
            .unwrap()
    };
    let prepare = run(
        "kv-reshard-checkpoints",
        &json!({"sources":seeds, "options":options,
        "destination_store_key_file":destination_key, "max_scan_bytes_per_store":262144}),
        Some(&prepared),
    );
    assert!(prepare.status.success(), "{prepare:?}");
    let plan = json!({"prepared_layout_directory":prepared,"transition_id":transition,
        "sources":attestations, "options":options, "destination_store_key_file":destination_key});
    let mut wrong_transition = plan.clone();
    wrong_transition["transition_id"] = json!("53".repeat(32));
    assert!(
        !run("kv-reshard-intent", &wrong_transition, Some(&serving))
            .status
            .success()
    );
    assert!(!prepared.join("reshard-activation.intent").exists());
    let intent = run("kv-reshard-intent", &plan, Some(&serving));
    assert!(intent.status.success(), "{intent:?}");
    let id = String::from_utf8(intent.stdout).unwrap();
    assert_eq!(
        run("kv-reshard-intent", &plan, Some(&serving)).stdout,
        id.as_bytes()
    );
    assert!(
        !run("kv-reshard-intent", &plan, Some(&root.join("alternate")))
            .status
            .success()
    );
    let activate = |plan| run("kv-reshard-activate", plan, Some(&serving));
    assert!(!activate(&plan).status.success());
    assert!(!serving.exists());

    for (index, retire) in retire_plans.iter_mut().enumerate() {
        retire["activation_id"] = json!(id.trim());
        if index == 0 {
            let old = start_worker(&sources[index]);
            let held = run("kv-reshard-retire", retire, None);
            assert!(!held.status.success(), "{held:?}");
            assert!(held.stdout.is_empty());
            drop(old);
        }
        let result = run("kv-reshard-retire", retire, None);
        assert!(result.status.success(), "{result:?}");
        assert_eq!(run("kv-reshard-retire", retire, None).stdout, result.stdout);
        let receipt = root.join(format!("retired-{index}.json"));
        fs::write(&receipt, &result.stdout).unwrap();
        let mut conflicting = retire.clone();
        conflicting["activation_id"] = json!("42".repeat(32));
        assert!(
            !run("kv-reshard-retire", &conflicting, None)
                .status
                .success()
        );
        if index == 0 {
            assert!(!activate(&plan).status.success());
            assert!(!serving.exists());
        } else {
            let mut forged: Value = serde_json::from_slice(&result.stdout).unwrap();
            forged["mac"][0] = json!(forged["mac"][0].as_u64().unwrap() ^ 1);
            fs::write(&receipt, forged.to_string()).unwrap();
            assert!(!activate(&plan).status.success());
            assert!(!serving.exists());
            fs::write(&receipt, result.stdout).unwrap();
        }
    }
    let result = activate(&plan);
    assert!(result.status.success(), "{result:?}");
    assert!(activate(&plan).status.success());

    let config_path = root.join("server.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&config_path).unwrap()).unwrap();
    config["data_root"] = json!(serving);
    let tokens = [ADMIN, READER, WRITER];
    config["projects"] =
        json!(tokens.iter().enumerate().map(|(index, token)| json!({
        "id":format!("shard-{index:03}"), "data_log_bytes":65536, "sql_log_bytes":65536,
        "max_live_keys_per_store":128, "max_in_flight":1, "store_key_file":destination_key,
        "kv_shard":{"layout":"to","index":index,"count":3},
        "credentials":[credential("admin", token, "admin", u64::MAX)],
    })).collect::<Vec<_>>());
    fs::write(config_path, config.to_string()).unwrap();
    let worker = target.start();
    let route = ShardedKv::new(
        "to".into(),
        tokens
            .iter()
            .enumerate()
            .map(|(index, token)| client(&target, worker.addr, format!("shard-{index:03}"), token))
            .collect(),
    )
    .unwrap();
    for (index, key) in keys.iter().enumerate() {
        assert_eq!(
            route.request(&Operation::KvGet { key }).unwrap(),
            format!("{:02x}", 40 + index)
        );
    }
    route
        .request(&Operation::kv_put(&keys[0], &[88]).unwrap())
        .unwrap();
    assert!(activate(&plan).status.success());
    assert_eq!(
        route.request(&Operation::KvGet { key: &keys[0] }).unwrap(),
        "58"
    );
}

#[test]
fn rust_client_routes_kv_to_distinct_shards() {
    use database_engine::remote::{Client, ClientOptions, Operation, ShardedKv};
    let left = Fixture::new();
    let right = Fixture::new();
    let start = |fixture: &Fixture, index| {
        let config_file = fixture.dir.path().join("server.json");
        let mut config: Value = serde_json::from_slice(&fs::read(&config_file).unwrap()).unwrap();
        config["projects"][0]["kv_shard"] =
            json!({"layout":"partition-1", "index":index, "count":2});
        fs::write(config_file, config.to_string()).unwrap();
        let server = fixture.start();
        let client = Client::with_ca_pem(
            ClientOptions {
                address: server.addr,
                server_name: "localhost".into(),
                project: "alpha".into(),
                credential: "admin".into(),
                token: ADMIN.into(),
                timeout: Duration::from_secs(3),
            },
            fixture.dir.path().join("cert.pem"),
        )
        .unwrap();
        (server, client)
    };
    let (_left_server, left_client) = start(&left, 0);
    let (_right_server, right_client) = start(&right, 1);
    let list = Operation::KvKeys {
        prefix: "",
        after: None,
        limit: 10,
    };
    assert!(
        matches!(left_client.request(&list), Err(database_engine::remote::Error::Server(code)) if code == "invalid_operation")
    );
    assert!(
        matches!(left_client.kv_put_many(&[("alpha", b"a"), ("beta", b"b")]),
        Err(database_engine::remote::Error::Server(code)) if code == "invalid_operation")
    );
    let client = ShardedKv::new("partition-1".into(), vec![left_client, right_client]).unwrap();
    assert!(matches!(
        client.request(&list),
        Err(database_engine::remote::Error::InvalidInput(_))
    ));
    for conditional in [
        Operation::KvComparePut {
            key: "alpha",
            expected_sha256: "missing",
            value_hex: "ff".into(),
        },
        Operation::KvCompareDelete {
            key: "alpha",
            expected_sha256: &"0".repeat(64),
        },
    ] {
        assert!(matches!(
            client.request(&conditional),
            Err(database_engine::remote::Error::InvalidInput(_))
        ));
    }
    for (key, value) in [("alpha", 1), ("çığ", 2)] {
        client
            .request(&Operation::kv_put(key, &[value]).unwrap())
            .unwrap();
        assert_eq!(
            client.request(&Operation::KvGet { key }).unwrap(),
            format!("0{value}")
        );
    }
}

#[test]
fn partitioned_document_points_and_sql_reads_preserve_shard_and_safety_boundaries() {
    use database_engine::remote::{
        Client, ClientOptions, Error, Operation, PartitionReadLimits, PartitionedProject,
        document_partition_index, kv_shard_index,
    };
    use database_engine::{CollectionSchema, SqlValue};

    let fixtures = [Fixture::new(), Fixture::new()];
    let first = fixtures[0].start();
    let second = fixtures[1].start();
    let addresses = [first.addr, second.addr];
    let client = |index: usize| {
        Client::new(
            ClientOptions {
                address: addresses[index],
                server_name: "localhost".into(),
                project: "alpha".into(),
                credential: "admin".into(),
                token: ADMIN.into(),
                timeout: Duration::from_secs(2),
            },
            fixtures[index].tls.clone(),
        )
        .unwrap()
    };
    let partitioned = PartitionedProject::new(vec![client(0), client(1)]).unwrap();
    assert!(PartitionedProject::new(vec![client(0), client(0)]).is_err());
    let limits = |bytes| PartitionReadLimits {
        timeout: Duration::from_secs(5),
        max_response_bytes: bytes,
    };
    let collection = "people";
    let schema = CollectionSchema::default();
    for index in 0..2 {
        let direct = client(index);
        direct
            .request(&Operation::DocumentCreate {
                collection,
                schema: &schema,
            })
            .unwrap();
        direct
            .request(
                &Operation::sql("CREATE TABLE records (id INT PRIMARY KEY, name TEXT)", &[])
                    .unwrap(),
            )
            .unwrap();
    }
    let names: Vec<_> = (0..2)
        .map(|index| {
            (0..)
                .map(|n| format!("İpek-{n}"))
                .find(|id| document_partition_index(collection, id, 2) == Some(index))
                .unwrap()
        })
        .collect();
    for (index, id) in names.iter().enumerate() {
        let document = json!({"owner":index});
        partitioned
            .document(&Operation::DocumentInsert {
                collection,
                id,
                document: &document,
            })
            .unwrap();
        let get = Operation::DocumentGet { collection, id };
        assert_eq!(client(index).request(&get).unwrap(), document);
        assert!(client(1 - index).request(&get).unwrap().is_null());
    }
    assert_eq!(
        partitioned
            .document_get_many(collection, &[&names[1], &names[0]], limits(4096))
            .unwrap(),
        [json!({"owner":1}), json!({"owner":0})]
    );
    let edited = json!({"owner":"edited"});
    partitioned
        .document(&Operation::DocumentReplace {
            collection,
            id: &names[1],
            document: &edited,
        })
        .unwrap();
    assert_eq!(
        partitioned
            .document(&Operation::DocumentGet {
                collection,
                id: &names[1]
            })
            .unwrap(),
        edited
    );
    partitioned
        .document(&Operation::DocumentDelete {
            collection,
            id: &names[1],
        })
        .unwrap();
    assert!(
        partitioned
            .document(&Operation::DocumentGet {
                collection,
                id: &names[1]
            })
            .unwrap()
            .is_null()
    );
    assert!(matches!(
        partitioned.document_get_many(collection, &[&names[0]], limits(2)),
        Err(Error::Limit)
    ));
    for index in 0..2 {
        let partition_key = (0..)
            .map(|n| format!("tenant-{n}"))
            .find(|name| kv_shard_index(name, 2) == Some(index))
            .unwrap();
        partitioned
            .sql_on(
                &partition_key,
                "INSERT INTO records VALUES (?, ?)",
                &[
                    SqlValue::Integer(i64::from(index)),
                    SqlValue::Text(format!("shard-{index}")),
                ],
            )
            .unwrap();
    }
    assert!(
        matches!(partitioned.sql_read_all("DELETE FROM records",&[],limits(4096)),
        Err(Error::Server(code)) if code=="invalid_operation")
    );
    let reads = partitioned
        .sql_read_all("SELECT name FROM records", &[], limits(4096))
        .unwrap();
    for (index, result) in reads.iter().enumerate() {
        assert_eq!(
            result,
            &json!({"columns":["name"],"rows":[[format!("shard-{index}")]]})
        );
    }
    assert!(matches!(
        partitioned.sql_read_all("SELECT name FROM records", &[], limits(2)),
        Err(Error::Limit)
    ));
    drop(second);
    assert!(
        partitioned
            .sql_read_all("SELECT name FROM records", &[], limits(4096))
            .is_err()
    );
}

#[test]
fn rust_client_verifies_the_peer_and_round_trips_all_data_models() {
    use database_engine::remote::{Client, ClientOptions, Error, Operation};
    use database_engine::{CollectionSchema, SqlValue};

    let fixture = Fixture::with_certificate_key(&[
        "ec",
        "-pkeyopt",
        "ec_paramgen_curve:prime256v1",
        "-pkeyopt",
        "ec_param_enc:named_curve",
    ]);
    let server = fixture.start();
    let opts = |name: &str, token: &str| ClientOptions {
        address: server.addr,
        server_name: name.into(),
        project: "alpha".into(),
        credential: "admin".into(),
        token: token.into(),
        timeout: Duration::from_secs(3),
    };
    let ca = fixture.dir.path().join("cert.pem");
    let client = Client::with_ca_pem(opts("localhost", ADMIN), &ca).unwrap();
    let get = Operation::KvGet { key: "binary" };
    client
        .request(&Operation::kv_put("binary", &[0, 255]).unwrap())
        .unwrap();
    assert_eq!(client.request(&get).unwrap(), "00ff");
    client
        .request(&Operation::kv_put("binλ", &[42]).unwrap())
        .unwrap();
    let mut session = client.open_session().unwrap();
    let keys = ["binary", "missing", "binλ", "binary"];
    let expected = [Some(vec![0, 255]), None, Some(vec![42]), Some(vec![0, 255])];
    assert_eq!(client.kv_get_many(&keys).unwrap(), expected);
    assert!(matches!(
        session.kv_get_many(&[]),
        Err(Error::InvalidInput(_))
    ));
    assert_eq!(session.kv_get_many(&keys).unwrap(), expected);
    client
        .kv_put_many(&[("pair/a", b"1"), ("pair/b", b"")])
        .unwrap();
    let pair = ["pair/a", "pair/b"];
    assert_eq!(
        session.kv_get_many(&pair).unwrap(),
        [Some(vec![49]), Some(vec![])]
    );
    session
        .kv_put_many(&[("pair/a", &[0, 255]), ("pair/b", b"2")])
        .unwrap();
    assert_eq!(
        client.kv_get_many(&pair).unwrap(),
        [Some(vec![0, 255]), Some(vec![50])]
    );
    let first = session
        .request(&Operation::KvKeys {
            prefix: "bin",
            after: None,
            limit: 1,
        })
        .unwrap();
    assert_eq!(first, json!({"keys":["binary"], "next_after":"binary"}));
    assert_eq!(
        session
            .request(&Operation::KvKeys {
                prefix: "bin",
                after: first["next_after"].as_str(),
                limit: 1
            })
            .unwrap(),
        json!({"keys":["binλ"],"next_after":null})
    );
    let create = Operation::KvComparePut {
        key: "guarded",
        expected_sha256: "missing",
        value_hex: "00ff".into(),
    };
    assert!(session.request(&create).unwrap().is_null());
    assert!(matches!(
        session.request(&create),
        Err(Error::Server(code)) if code == "conflict"
    ));
    let digest = hex_bytes(&Sha256::digest([0, 255]));
    let remove = Operation::KvCompareDelete {
        key: "guarded",
        expected_sha256: &digest,
    };
    assert!(
        session
            .request(&Operation::KvComparePut {
                key: "guarded",
                expected_sha256: &digest,
                value_hex: String::new(),
            })
            .unwrap()
            .is_null()
    );
    assert!(matches!(
        session.request(&remove),
        Err(Error::Server(code)) if code == "conflict"
    ));
    assert_eq!(
        session
            .request(&Operation::KvGet { key: "guarded" })
            .unwrap(),
        ""
    );
    let empty = hex_bytes(&Sha256::digest([]));
    assert!(
        client
            .request(&Operation::KvCompareDelete {
                key: "guarded",
                expected_sha256: &empty,
            })
            .unwrap()
            .is_null()
    );
    assert!(
        session
            .request(&Operation::KvGet { key: "guarded" })
            .unwrap()
            .is_null()
    );
    // Protocol refusals can terminate the peer connection. Never allow
    // the next operation onto that stream, even if the peer stays open.
    assert!(matches!(
        session.request(&Operation::KvCompareDelete {
            key: "guarded",
            expected_sha256: "missing",
        }),
        Err(Error::Server(code)) if code == "invalid_request"
    ));
    assert!(matches!(
        session.request(&create),
        Err(Error::Connect(error)) if error.kind() == std::io::ErrorKind::NotConnected
    ));
    assert!(
        client
            .request(&Operation::KvGet { key: "guarded" })
            .unwrap()
            .is_null()
    );
    drop(session);

    let schema = CollectionSchema::default();
    client
        .request(&Operation::DocumentCreate {
            collection: "people",
            schema: &schema,
        })
        .unwrap();
    let document = json!({"name": "Emir"});
    client
        .request(&Operation::DocumentInsert {
            collection: "people",
            id: "1",
            document: &document,
        })
        .unwrap();
    assert_eq!(
        client
            .request(&Operation::DocumentGet {
                collection: "people",
                id: "1"
            })
            .unwrap(),
        document
    );

    let sql = |text, params: &[SqlValue]| {
        client
            .request(&Operation::sql(text, params).unwrap())
            .unwrap()
    };
    sql("CREATE TABLE numbers (id INTEGER PRIMARY KEY)", &[]);
    sql(
        "INSERT INTO numbers VALUES (?)",
        &[SqlValue::Integer(i64::MAX)],
    );
    assert_eq!(
        sql("SELECT id FROM numbers", &[])["rows"],
        json!([[i64::MAX]])
    );

    let wrong_dns = Client::with_ca_pem(opts("wrong.example", ADMIN), &ca).unwrap();
    assert!(matches!(wrong_dns.request(&get), Err(Error::Connect(_))));
    let wrong_token = Client::with_ca_pem(opts("localhost", OTHER), &ca).unwrap();
    assert!(
        matches!(wrong_token.request(&get), Err(Error::Server(code)) if code == "unauthorized")
    );
    let too_large = json!({"name": "x".repeat(256 * 1024)});
    assert!(matches!(
        client.request(&Operation::DocumentReplace {
            collection: "people",
            id: "1",
            document: &too_large
        }),
        Err(Error::Limit)
    ));
}

#[test]
fn api_key_scope_applies_distinct_permissions_to_each_dataset() {
    let fixture = Fixture::new();
    let path = fixture.dir.path().join("server.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    let alpha = &mut config["projects"][0]["credentials"];
    for (name, token, role) in [
        ("scoped-read", READER, "read"),
        ("scoped-write", WRITER, "write"),
    ] {
        let mut grant = credential(name, token, role, u64::MAX);
        grant["scope"] = json!({
            "kv_prefixes": {"public/":"read", "metrics/":"write", "metrics/audit/":"read", "ingest/":"write_only"},
            "document_collections": {"public":"read", "metrics":"write"}
        });
        let list = alpha.as_array_mut().unwrap();
        let original = list
            .iter()
            .position(|prior| prior["token_sha256"] == grant["token_sha256"])
            .unwrap();
        list[original] = grant;
    }
    fs::write(&path, config.to_string()).unwrap();
    let server = fixture.start();
    let call =
        |credential, token, operation| fixture.send(&server, "alpha", credential, token, operation);
    let public_put = json!({"op":"kv_put", "key":"public/a", "value_hex":"11"});
    assert_eq!(call("admin", ADMIN, public_put.clone())["ok"], true);
    assert_eq!(call("scoped-write", WRITER, public_put), error("forbidden"));
    assert_eq!(
        call(
            "scoped-write",
            WRITER,
            json!({"op":"kv_get", "key":"public/a"})
        )["result"],
        "11"
    );
    let metrics_put = json!({"op":"kv_put", "key":"metrics/a", "value_hex":"22"});
    assert_eq!(
        call("scoped-read", READER, metrics_put.clone()),
        error("forbidden")
    );
    assert_eq!(call("scoped-write", WRITER, metrics_put)["ok"], true);
    assert_eq!(
        call(
            "scoped-read",
            READER,
            json!({"op":"kv_get", "key":"metrics/a"})
        )["result"],
        "22"
    );
    assert_eq!(
        call(
            "scoped-write",
            WRITER,
            json!({"op":"kv_put", "key":"metrics/audit/a", "value_hex":"33"})
        ),
        error("forbidden")
    );
    assert_eq!(
        call(
            "scoped-write",
            WRITER,
            json!({"op":"kv_put", "key":"ingest/a", "value_hex":"44"})
        )["ok"],
        true
    );
    assert_eq!(
        call(
            "scoped-write",
            WRITER,
            json!({"op":"kv_get", "key":"ingest/a"})
        ),
        error("forbidden")
    );
    for key in ["public", "Public/a", "publicity/a", "private/a"] {
        assert_eq!(
            call("scoped-read", READER, json!({"op":"kv_get", "key":key})),
            error("forbidden")
        );
        assert_eq!(
            call("scoped-write", WRITER, json!({"op":"kv_delete", "key":key})),
            error("forbidden")
        );
    }
    for collection in ["public", "metrics"] {
        assert_eq!(
            call(
                "admin",
                ADMIN,
                json!({"op":"document_create", "collection":collection, "schema":{"fields":[]}})
            )["ok"],
            true
        );
        let insert =
            json!({"op":"document_insert", "collection":collection, "id":"a", "document":{"x":10}});
        assert_eq!(
            call("scoped-write", WRITER, insert.clone())["ok"],
            collection == "metrics"
        );
        if collection == "public" {
            assert_eq!(call("admin", ADMIN, insert)["ok"], true);
        }
        assert_eq!(
            call(
                "scoped-write",
                WRITER,
                json!({"op":"document_get", "collection":collection, "id":"a"})
            )["result"],
            json!({"x":10})
        );
    }
    assert_eq!(
        call(
            "scoped-read",
            READER,
            json!({"op":"document_get", "collection":"private", "id":"a"})
        ),
        error("forbidden")
    );
    assert_eq!(
        call(
            "scoped-write",
            WRITER,
            json!({"op":"sql", "statement":"SELECT * FROM private"})
        ),
        error("forbidden")
    );
}

#[test]
fn a_null_credential_scope_fails_closed_at_startup() {
    let fixture = Fixture::new();
    let path = fixture.dir.path().join("server.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    config["projects"][0]["credentials"][0]["scope"] = Value::Null;
    fs::write(&path, config.to_string()).unwrap();
    let result = launch(&path).wait_with_output().unwrap();
    assert!(!result.status.success());
    assert!(!fixture.dir.path().join("projects/alpha").exists());
}

#[test]
fn sql_row_writes_validate_effective_insert_values_and_confine_mutations() {
    let fixture = Fixture::new();
    let path = fixture.dir.path().join("server.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    config["projects"][0]["credentials"][2]["scope"] = json!({
        "sql_tables": {"items":"write", "global_items":"write", "global_codes":"write", "ingest":"write_only"},
        "sql_row_filters": {
            "items":{"column":"tenant","equals":"a","allow_writes":true},
            "global_items":{"column":"tenant","equals":"a","allow_writes":true},
            "global_codes":{"column":"tenant","equals":"a","allow_writes":true},
            "ingest":{"column":"tenant","equals":"a","allow_writes":true}
        }
    });
    fs::write(&path, config.to_string()).unwrap();
    let server = fixture.start();
    let sql = |admin: bool, statement, params: Value| {
        let (identity, token) = if admin {
            ("admin", ADMIN)
        } else {
            ("writer", WRITER)
        };
        fixture.send(
            &server,
            "alpha",
            identity,
            token,
            json!({"op":"sql","statement":statement,"params":params}),
        )
    };
    for statement in [
        "CREATE TABLE items (tenant VARCHAR(16), id INT, qty INT DEFAULT 6, PRIMARY KEY (tenant, id), UNIQUE (tenant, qty))",
        "CREATE TABLE global_items (id INT PRIMARY KEY, tenant VARCHAR(16))",
        "CREATE TABLE global_codes (tenant VARCHAR(16), id INT UNIQUE, PRIMARY KEY (tenant, id))",
        "CREATE TABLE ingest (tenant VARCHAR(16) PRIMARY KEY, qty INT)",
        "INSERT INTO items VALUES ('a', 1, 4), ('b', 1, 4), ('b', 3, 6)",
    ] {
        let result = sql(true, statement, json!([]));
        assert_eq!(result["ok"], true, "{statement}: {result}");
    }
    for statement in [
        "INSERT INTO items VALUES ('a', 5, 5), ('b', 2, 9)",
        "UPDATE items SET tenant = 'b' WHERE id = 1",
        "INSERT INTO global_items VALUES (1, 'a')",
        "INSERT INTO global_codes VALUES ('a', 1)",
        "INSERT INTO ingest VALUES ('b', 4)",
        "SELECT * FROM ingest",
    ] {
        assert_eq!(
            sql(false, statement, json!([])),
            error("forbidden"),
            "{statement}"
        );
    }
    assert_eq!(
        sql(
            false,
            "INSERT INTO items (tenant, id) VALUES (?, ?)",
            json!(["a", 2])
        )["ok"],
        true
    );
    assert_eq!(
        sql(false, "INSERT INTO ingest VALUES (?, ?)", json!(["a", 4]))["ok"],
        true
    );
    assert_eq!(
        sql(
            false,
            "UPDATE items SET qty = ? WHERE tenant = 'b' OR id = 1",
            json!([5])
        )["result"]["rows"],
        1
    );
    assert_eq!(
        sql(
            false,
            "DELETE FROM items WHERE tenant = 'b' OR id = 2",
            json!([])
        )["result"]["rows"],
        1
    );
    assert_eq!(
        sql(
            true,
            "SELECT tenant, id, qty FROM items ORDER BY tenant, id",
            json!([])
        )["result"]["rows"],
        json!([["a", 1, 5], ["b", 1, 4], ["b", 3, 6]])
    );
}

#[test]
fn sql_table_scopes_deny_indirect_table_reads_and_foreign_key_writes() {
    let fixture = Fixture::new();
    let path = fixture.dir.path().join("server.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    config["projects"][0]["credentials"][1]["scope"] = json!({
        "sql_tables": {"sales":"read"},
        "sql_row_filters": {"sales":{"column":"tenant","equals":"b"}}
    });
    config["projects"][0]["credentials"][2]["scope"] = json!({
        "sql_tables": {"catalog":"read", "measurements":"write", "ingest":"write_only", "sales":"write"},
        "sql_row_filters": {"sales":{"column":"tenant","equals":"a"}}
    });
    fs::write(&path, config.to_string()).unwrap();
    let server = fixture.start();
    let sql = |identity, token, statement| {
        fixture.send(
            &server,
            "alpha",
            identity,
            token,
            json!({"op":"sql", "statement":statement}),
        )
    };
    for statement in [
        "CREATE TABLE catalog (id INT PRIMARY KEY)",
        "CREATE TABLE measurements (id INT UNIQUE, recorded_at INT, PRIMARY KEY (recorded_at, id))",
        "CREATE TABLE ingest (id INT PRIMARY KEY)",
        "CREATE TABLE private (id INT PRIMARY KEY)",
        "CREATE TABLE sales (id INT PRIMARY KEY, tenant VARCHAR(32), UNIQUE (tenant, id))",
        "INSERT INTO catalog VALUES (1)",
        "INSERT INTO private VALUES (1)",
        "INSERT INTO sales VALUES (1, 'b'), (2, 'a'), (3, NULL), (4, 'a')",
    ] {
        let result = sql("admin", ADMIN, statement);
        assert_eq!(result["ok"], true, "{statement}: {result}");
    }
    // Exercise the same parsed text first under an unrestricted credential
    // and then under both a denied and a row-filtered scope.
    let read = |identity, token, statement| {
        fixture.send(
            &server,
            "alpha",
            identity,
            token,
            json!({"op":"sql_read", "statement":statement}),
        )
    };
    for _ in 0..2 {
        assert_eq!(
            read("admin", ADMIN, "SELECT * FROM private")["result"]["rows"],
            json!([[1]])
        );
    }
    assert_eq!(
        read("writer", WRITER, "SELECT * FROM private"),
        error("forbidden")
    );
    assert_eq!(
        read("admin", ADMIN, "SELECT id FROM sales ORDER BY id")["result"]["rows"],
        json!([[1], [2], [3], [4]])
    );
    assert_eq!(
        read("writer", WRITER, "SELECT id FROM sales ORDER BY id")["result"]["rows"],
        json!([[2], [4]])
    );
    assert_eq!(
        read("reader", READER, "SELECT id FROM sales ORDER BY id")["result"]["rows"],
        json!([[1]])
    );
    let wildcard = "SELECT * FROM sales ORDER BY id";
    for _ in 0..2 {
        let result = read("admin", ADMIN, wildcard);
        assert_eq!(result["result"]["columns"], json!(["id", "tenant"]));
    }
    let alter = sql("admin", ADMIN, "ALTER TABLE sales ADD COLUMN qty INT");
    assert_eq!(alter["ok"], true, "{alter}");
    let result = read("admin", ADMIN, wildcard);
    assert_eq!(result["result"]["columns"], json!(["id", "tenant", "qty"]));
    assert_eq!(
        read("reader", READER, wildcard)["result"]["rows"],
        json!([[1, "b", null]])
    );
    assert_eq!(
        read("writer", WRITER, wildcard)["result"]["rows"],
        json!([[2, "a", null], [4, "a", null]])
    );
    assert_eq!(
        sql("writer", WRITER, "SELECT id FROM catalog")["result"]["rows"],
        json!([[1]])
    );
    assert_eq!(
        sql(
            "writer",
            WRITER,
            "INSERT INTO measurements VALUES (1, 100), (2, 200)"
        )["ok"],
        true
    );
    assert_eq!(
        sql(
            "writer",
            WRITER,
            "SELECT id FROM measurements WHERE recorded_at >= 150 ORDER BY recorded_at"
        )["result"]["rows"],
        json!([[2]])
    );
    assert_eq!(
        sql("writer", WRITER, "INSERT INTO ingest VALUES (1)")["ok"],
        true
    );
    for (statement, rows) in [
        (
            "SELECT c.id FROM catalog AS c JOIN measurements AS m ON c.id = m.id",
            json!([[1]]),
        ),
        (
            "SELECT id FROM sales WHERE tenant = 'b' OR id >= 0 ORDER BY id LIMIT 1",
            json!([[2]]),
        ),
        ("SELECT id FROM sales WHERE id = 1", json!([])),
        ("SELECT count(*) FROM sales", json!([[2]])),
    ] {
        assert_eq!(
            sql("writer", WRITER, statement)["result"]["rows"],
            rows,
            "{statement}"
        );
    }
    for statement in [
        "SELECT * FROM ingest",
        "SELECT * FROM private",
        "INSERT INTO catalog VALUES (2)",
        "SELECT (SELECT id FROM private) FROM catalog",
        "SELECT id FROM catalog WHERE id IN (SELECT id FROM private)",
        "SELECT catalog.id FROM catalog JOIN private ON catalog.id = private.id",
        "SELECT catalog.id FROM catalog JOIN sales ON catalog.id = sales.id",
        "SELECT c.id FROM (SELECT id FROM private) AS c JOIN catalog ON c.id = catalog.id",
        "WITH c AS (SELECT id FROM private) SELECT c.id FROM c JOIN catalog ON c.id = catalog.id",
        "SELECT id FROM sales WHERE id IN (SELECT id FROM catalog)",
        "UPDATE sales SET tenant = 'b' WHERE id = 2",
        "DELETE FROM sales WHERE id = 2",
        "INSERT INTO sales VALUES (5, 'a')",
        "WITH leaked AS (SELECT id FROM private) SELECT id FROM leaked",
        "INSERT INTO measurements VALUES ((SELECT id FROM private), 0)",
        "UPDATE measurements SET recorded_at = (SELECT id FROM private)",
    ] {
        assert_eq!(
            sql("writer", WRITER, statement),
            error("forbidden"),
            "{statement}"
        );
    }
    assert_eq!(
        sql(
            "admin",
            ADMIN,
            "CREATE TABLE linked (id INT PRIMARY KEY, parent INT REFERENCES measurements(id) ON DELETE CASCADE)"
        )["ok"],
        true
    );
    assert_eq!(
        sql("admin", ADMIN, "INSERT INTO linked VALUES (1, 1)")["ok"],
        true
    );
    assert_eq!(
        sql("writer", WRITER, "DELETE FROM measurements WHERE id = 1"),
        error("forbidden")
    );
    assert_eq!(
        sql("admin", ADMIN, "SELECT id FROM linked")["result"]["rows"],
        json!([[1]])
    );
    assert_eq!(
        sql("writer", WRITER, "SELECT id FROM measurements ORDER BY id")["result"]["rows"],
        json!([[1], [2]])
    );
}

#[test]
fn sigterm_closes_the_listener_and_drains_an_admitted_mutation() {
    use rustix::process::{Pid, Signal, kill_process};

    let fixture = Fixture::new();
    let mut server = fixture.start();
    let mut connection = fixture.connection(&server, false);
    connection.conn.complete_io(&mut connection.sock).unwrap();
    let request = json!({
        "version":1, "project":"alpha", "credential":"admin", "token":ADMIN,
        "operation":{"op":"kv_put","key":"drained","value_hex":"12"}
    })
    .to_string();
    // Keep an admitted request in flight when shutdown starts.
    connection
        .write_all(&(request.len() as u32).to_be_bytes())
        .unwrap();
    kill_process(
        Pid::from_raw(server.child.id() as i32).unwrap(),
        Signal::TERM,
    )
    .unwrap();
    let stop_deadline = std::time::Instant::now() + Duration::from_secs(2);
    loop {
        match TcpStream::connect_timeout(&server.addr, Duration::from_millis(50)) {
            Err(error) if error.kind() == std::io::ErrorKind::ConnectionRefused => break,
            _ => {
                assert!(
                    std::time::Instant::now() < stop_deadline,
                    "listener stayed open"
                );
                std::thread::sleep(Duration::from_millis(10));
            }
        }
    }
    assert!(server.child.try_wait().unwrap().is_none());
    connection.write_all(request.as_bytes()).unwrap();
    assert_eq!(response(&mut connection), json!({"ok":true,"result":null}));
    drop(connection);
    let exit_deadline = std::time::Instant::now() + Duration::from_secs(3);
    loop {
        if let Some(status) = server.child.try_wait().unwrap() {
            assert!(status.success());
            break;
        }
        assert!(
            std::time::Instant::now() < exit_deadline,
            "server did not drain"
        );
        std::thread::sleep(Duration::from_millis(10));
    }
    let server = fixture.start();
    let get = json!({"op":"kv_get","key":"drained"});
    assert_eq!(
        fixture.send(&server, "alpha", "admin", ADMIN, get)["result"],
        "12"
    );
}

#[test]
fn credential_reloads_rotate_revoke_and_reject_invalid_snapshots_atomically() {
    use rustix::process::{Pid, Signal, kill_process};

    const ROTATED: &str = "0606060606060606060606060606060606060606060606060606060606060606";
    let fixture = Fixture::new();
    let root = fixture.dir.path();
    let config_path = root.join("server.json");
    let credentials_path = root.join("credentials.json");
    let stderr_path = root.join("server.stderr");
    let mut config: Value = serde_json::from_slice(&fs::read(&config_path).unwrap()).unwrap();
    config["credentials_file"] = json!(credentials_path);
    let mut auth = json!({"projects":[]});
    for project in config["projects"].as_array_mut().unwrap() {
        let credentials = project
            .as_object_mut()
            .unwrap()
            .remove("credentials")
            .unwrap();
        auth["projects"]
            .as_array_mut()
            .unwrap()
            .push(json!({"id":project["id"], "credentials":credentials}));
    }
    fs::write(&config_path, config.to_string()).unwrap();
    let publish = |value: &Value| {
        let temporary = root.join("credentials.tmp");
        fs::write(&temporary, value.to_string()).unwrap();
        fs::rename(temporary, &credentials_path).unwrap();
    };
    publish(&auth);
    let server = Fixture::wait_ready(
        Command::new(env!("CARGO_BIN_EXE_emda-server"))
            .arg(&config_path)
            .stdout(Stdio::piped())
            .stderr(fs::File::create(&stderr_path).unwrap())
            .spawn()
            .unwrap(),
    );

    let get = |project, identity, token| {
        fixture.send(
            &server,
            project,
            identity,
            token,
            json!({"op":"kv_get","key":"durable"}),
        )
    };
    assert_eq!(
        fixture.send(
            &server,
            "alpha",
            "admin",
            ADMIN,
            json!({"op":"kv_put","key":"durable","value_hex":"ab"})
        )["ok"],
        true
    );
    let reload = |message: &str| {
        kill_process(
            Pid::from_raw(server.child.id() as i32).unwrap(),
            Signal::HUP,
        )
        .unwrap();
        let deadline = std::time::Instant::now() + Duration::from_secs(3);
        loop {
            let log = fs::read_to_string(&stderr_path).unwrap();
            if log.contains(message) {
                assert!(!log.contains(ROTATED));
                assert!(!log.contains(ADMIN));
                break;
            }
            assert!(
                std::time::Instant::now() < deadline,
                "missing reload result"
            );
            std::thread::sleep(Duration::from_millis(10));
        }
    };

    let mut next = auth.clone();
    next["projects"][0]["credentials"] = json!([credential("admin", ROTATED, "read", u64::MAX)]);
    let mut invalid = next.clone();
    invalid["projects"][1]["credentials"] =
        json!([credential("other", ROTATED, "admin", u64::MAX)]);
    publish(&invalid);
    reload("listener TLS configuration reloaded");
    assert!(
        fs::read_to_string(&stderr_path)
            .unwrap()
            .contains("rejected credential reload")
    );
    assert_eq!(get("alpha", "admin", ADMIN)["result"], "ab");
    assert_eq!(get("alpha", "admin", ROTATED), error("unauthorized"));
    assert_eq!(get("beta", "admin", OTHER)["ok"], true);

    next["projects"][1]["credentials"] = json!([]);
    publish(&next);
    // Even a broken identity update must not block revocation.
    let key = root.join("key.pem");
    let saved = fs::read(&key).unwrap();
    fs::write(&key, b"invalid private key").unwrap();
    reload("listener TLS reload failed");
    assert!(
        fs::read_to_string(&stderr_path)
            .unwrap()
            .contains("credential policy reloaded")
    );
    fs::write(key, saved).unwrap();
    assert_eq!(get("alpha", "admin", ADMIN), error("unauthorized"));
    assert_eq!(get("alpha", "reader", READER), error("unauthorized"));
    assert_eq!(get("beta", "admin", OTHER), error("unauthorized"));
    assert_eq!(get("alpha", "admin", ROTATED)["result"], "ab");
    assert_eq!(
        fixture.send(
            &server,
            "alpha",
            "admin",
            ROTATED,
            json!({"op":"kv_put","key":"durable","value_hex":"ff"})
        ),
        error("forbidden")
    );

    drop(server);
    let server = fixture.start();
    assert_eq!(
        fixture.send(
            &server,
            "alpha",
            "admin",
            ROTATED,
            json!({"op":"kv_get","key":"durable"})
        )["result"],
        "ab"
    );
}

#[test]
fn a_project_rate_limit_preserves_other_projects_admission() {
    let fixture = Fixture::new();
    let path = fixture.dir.path().join("server.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    config["projects"][0]["request_rate"] = json!({"requests_per_second":1,"burst":1});
    config["projects"][0]["idle_timeout_ms"] = 500.into();
    fs::write(&path, config.to_string()).unwrap();
    let server = fixture.start();
    let status = json!({"op":"project_status"});
    assert_eq!(
        fixture.send(&server, "alpha", "reader", READER, status.clone()),
        error("forbidden")
    );
    let initial = fixture.send(&server, "alpha", "admin", ADMIN, status.clone());
    assert_eq!(initial["result"]["storage"], "closed");
    assert!(
        !fixture
            .dir
            .path()
            .join("projects/alpha/data/store.lock")
            .exists()
    );
    let get = json!({"op":"kv_get","key":"rate"});
    assert_eq!(
        fixture.send(&server, "alpha", "admin", OTHER, get.clone()),
        error("unauthorized")
    );
    assert_eq!(
        fixture.send(&server, "alpha", "admin", ADMIN, get.clone())["ok"],
        true
    );
    let mut throttled = false;
    for _ in 0..5 {
        if fixture.send(
            &server,
            "alpha",
            "admin",
            ADMIN,
            json!({"op":"project_usage"}),
        ) == error("rate_limited")
        {
            throttled = true;
            break;
        }
    }
    assert!(
        throttled,
        "no immediate request encountered the exhausted rate budget"
    );
    assert_eq!(
        fixture.send(&server, "beta", "admin", OTHER, get)["ok"],
        true
    );
    let alpha = fixture.send(&server, "alpha", "admin", ADMIN, status.clone());
    assert_eq!(
        alpha["result"]["request_rate"],
        json!({"requests_per_second":1,"burst":1})
    );
    assert_eq!(alpha["result"]["requests"]["rate_limited"], 1);
    let beta = fixture.send(&server, "beta", "admin", OTHER, status);
    assert_eq!(beta["result"]["requests"]["rate_limited"], 0);
}

#[test]
fn operator_key_commands_preserve_scopes_and_update_live_credentials() {
    use rustix::process::{Pid, Signal, kill_process};
    use std::os::unix::fs::{MetadataExt, PermissionsExt};

    let fixture = Fixture::new();
    let root = fixture.dir.path();
    let path = root.join("server.json");
    let policy = root.join("keys.json");
    let scope = root.join("scope.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    for project in config["projects"].as_array_mut().unwrap() {
        project.as_object_mut().unwrap().remove("credentials");
    }
    config["credentials_file"] = json!(policy);
    fs::write(&path, config.to_string()).unwrap();
    fs::write(
        &scope,
        json!({"kv_prefixes":{"tenant/":"write"}}).to_string(),
    )
    .unwrap();
    fs::write(
        &policy,
        json!({"projects":[
            {"id":"alpha","credentials":[]},
            {"id":"beta","credentials":[]}
        ]})
        .to_string(),
    )
    .unwrap();
    fs::set_permissions(&policy, fs::Permissions::from_mode(0o640)).unwrap();
    let server = fixture.start();
    let run = |args: &[&str]| {
        Command::new(env!("CARGO_BIN_EXE_emda-server"))
            .arg("keys")
            .arg(&path)
            .args(args)
            .output()
            .unwrap()
    };
    let issue = |id| {
        run(&[
            "issue",
            "alpha",
            id,
            "write",
            "4102444800",
            scope.to_str().unwrap(),
        ])
    };
    let (issued, other) = std::thread::scope(|s| {
        let parallel = s.spawn(|| issue("operator-two"));
        (issue("operator"), parallel.join().unwrap())
    });
    let token = |output: std::process::Output| {
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
        let token = String::from_utf8(output.stdout).unwrap().trim().to_owned();
        assert_eq!(token.len(), 64);
        token
    };
    let original = token(issued);
    let other_token = token(other);
    assert_ne!(original, other_token);
    assert_eq!(fs::metadata(&policy).unwrap().mode() & 0o777, 0o640);
    assert!(!fs::read_to_string(&policy).unwrap().contains(&original));
    let listing = run(&["list", "alpha"]);
    assert!(listing.status.success());
    let listing = String::from_utf8(listing.stdout).unwrap();
    assert!(listing.contains("operator-two"));
    assert!(listing.contains("tenant/"));
    assert!(!listing.contains("token_sha256"));
    assert!(!listing.contains(&original));

    let reload = || {
        kill_process(
            Pid::from_raw(server.child.id() as i32).unwrap(),
            Signal::HUP,
        )
        .unwrap()
    };
    let call = |secret: &str, operation: Value| {
        fixture.send(&server, "alpha", "operator", secret, operation)
    };
    let get = json!({"op":"kv_get","key":"tenant/1"});
    let check_reload = |secret, expected: &Value| {
        let deadline = std::time::Instant::now() + Duration::from_secs(3);
        while call(secret, get.clone()) != *expected {
            assert!(
                std::time::Instant::now() < deadline,
                "key command did not reload"
            );
            std::thread::sleep(Duration::from_millis(15));
        }
    };
    let denied = error("unauthorized");
    assert_eq!(call(&original, get.clone()), denied);
    let before_duplicate = fs::read(&policy).unwrap();
    assert!(!issue("operator").status.success());
    assert_eq!(fs::read(&policy).unwrap(), before_duplicate);
    reload();
    check_reload(&original, &json!({"ok":true,"result":null}));
    assert_eq!(
        call(
            &original,
            json!({"op":"kv_put","key":"tenant/1","value_hex":"11"})
        )["ok"],
        true
    );
    assert_eq!(
        call(&original, json!({"op":"kv_get","key":"private/1"})),
        error("forbidden")
    );

    let rotated = token(run(&["rotate", "alpha", "operator", "4102444801"]));
    reload();
    check_reload(&rotated, &json!({"ok":true,"result":"11"}));
    assert_eq!(
        call(&rotated, json!({"op":"kv_get","key":"private/1"})),
        error("forbidden")
    );
    assert_eq!(call(&original, get.clone()), denied);

    assert!(run(&["revoke", "alpha", "operator"]).status.success());
    reload();
    check_reload(&rotated, &denied);
    let remaining = fixture.send(&server, "alpha", "operator-two", &other_token, get);
    assert_eq!(remaining["result"], "11");
    fs::set_permissions(&policy, fs::Permissions::from_mode(0o666)).unwrap();
    assert!(!run(&["list", "alpha"]).status.success());
}

#[test]
fn management_accounts_delegate_keys_without_crossing_project_boundaries() {
    use std::os::unix::net::UnixStream;

    const MANAGER: &str = "1111111111111111111111111111111111111111111111111111111111111111";
    let fixture = Fixture::new();
    let root = fixture.dir.path();
    let config_path = root.join("server.json");
    let policy = root.join("keys.json");
    let accounts = root.join("accounts.json");
    let socket = root.join("management.sock");
    let mut config: Value = serde_json::from_slice(&fs::read(&config_path).unwrap()).unwrap();
    let mut policies = Vec::new();
    for project in config["projects"].as_array_mut().unwrap() {
        let credentials = project
            .as_object_mut()
            .unwrap()
            .remove("credentials")
            .unwrap();
        policies.push(json!({"id":project["id"],"credentials":credentials}));
    }
    write_private_fixture(&policy, json!({"projects":policies}).to_string());
    config["credentials_file"] = json!(policy);
    config["credentials_poll_ms"] = 100.into();
    fs::write(&config_path, config.to_string()).unwrap();
    let digest = format!("{:x}", Sha256::digest([0x11_u8; 32]));
    let identity = json!({"id":"automation","token_sha256":digest,"expires_unix_seconds":4102444800_u64,
        "projects":{"alpha":"manage_write","beta":"list"}});
    write_private_fixture(&accounts, json!({"accounts":[identity]}).to_string());
    let data = fixture.start();
    let start_manager = || {
        let mut child = Command::new(env!("CARGO_BIN_EXE_emda-server"))
            .arg("key-api")
            .args([&config_path, &accounts, &policy, &socket])
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit())
            .spawn()
            .unwrap();
        let mut msg = String::new();
        BufReader::new(child.stdout.take().unwrap())
            .read_line(&mut msg)
            .unwrap();
        assert_eq!(msg.trim(), "READY");
        Running {
            child,
            addr: data.addr,
        }
    };
    let manager = start_manager();
    let request = |token, project, operation| {
        let mut stream = UnixStream::connect(&socket).unwrap();
        stream
            .set_read_timeout(Some(Duration::from_secs(4)))
            .unwrap();
        let body =
            json!({"account":"automation","token":token,"project":project,"operation":operation})
                .to_string();
        stream
            .write_all(&(body.len() as u32).to_be_bytes())
            .unwrap();
        stream.write_all(body.as_bytes()).unwrap();
        response(&mut stream)
    };

    let list = json!({"op":"list"});
    assert_eq!(request(ADMIN, "alpha", list.clone()), error("unauthorized"));
    assert_eq!(
        request(MANAGER, "unknown", list.clone()),
        error("forbidden")
    );
    assert_eq!(
        request(MANAGER, "beta", json!({"op":"revoke","id":"admin"})),
        error("forbidden")
    );
    assert_eq!(
        request(MANAGER, "alpha", json!({"op":"revoke","id":"admin"})),
        error("forbidden")
    );
    let issue = |role| {
        json!({"op":"issue","id":"ingestor","role":role,"expires_unix_seconds":4102444700_u64,
        "scope":{"kv_prefixes":{"events/":"write"}}})
    };
    assert_eq!(
        request(MANAGER, "alpha", issue("admin")),
        error("forbidden")
    );
    let created = request(MANAGER, "alpha", issue("write"));
    let token = created["result"]["token"].as_str().unwrap();
    let listing = request(MANAGER, "alpha", list.clone()).to_string();
    assert!(listing.contains("ingestor"));
    assert!(!listing.contains(token));
    assert!(!listing.contains("token_sha256"));

    let send = |secret: &str, op| fixture.send(&data, "alpha", "ingestor", secret, op);
    let kv_get = json!({"op":"kv_get","key":"events/1"});
    let await_policy = |secret: &str, expected: Value| {
        let deadline = std::time::Instant::now() + Duration::from_secs(4);
        while send(secret, kv_get.clone()) != expected {
            assert!(
                std::time::Instant::now() < deadline,
                "credential change did not propagate"
            );
            std::thread::sleep(Duration::from_millis(20));
        }
    };
    await_policy(token, json!({"ok":true,"result":null}));
    assert_eq!(send(MANAGER, kv_get.clone()), error("unauthorized"));
    assert_eq!(
        send(token, json!({"op":"kv_get","key":"private/1"})),
        error("forbidden")
    );
    assert_eq!(
        send(
            token,
            json!({"op":"kv_put","key":"events/1","value_hex":"aa"})
        )["ok"],
        true
    );

    let rotated = request(
        MANAGER,
        "alpha",
        json!({"op":"rotate","id":"ingestor","expires_unix_seconds":4102444701_u64}),
    );
    let new_token = rotated["result"]["token"].as_str().unwrap();
    await_policy(new_token, json!({"ok":true,"result":"aa"}));
    assert_eq!(send(token, kv_get.clone()), error("unauthorized"));
    drop(manager);
    let _manager = start_manager();
    assert!(
        request(MANAGER, "alpha", list.clone())
            .to_string()
            .contains("ingestor")
    );
    assert_eq!(
        request(MANAGER, "alpha", json!({"op":"revoke","id":"ingestor"}))["ok"],
        true
    );
    await_policy(new_token, error("unauthorized"));
    fs::write(&accounts, json!({"accounts":[]}).to_string()).unwrap();
    assert_eq!(request(MANAGER, "alpha", list), error("unauthorized"));
}

#[test]
fn remote_key_gateway_requires_client_certificate_and_management_grant() {
    use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD as BASE64URL};
    use rustls::pki_types::PrivateKeyDer;
    use std::time::{SystemTime, UNIX_EPOCH};

    let fixture = Fixture::new();
    let root = fixture.dir.path();
    let path = root.join("server.json");
    let policy = root.join("policy.json");
    let accounts = root.join("accounts.json");
    let gateway = root.join("gateway.json");
    let mut config: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    for project in config["projects"].as_array_mut().unwrap() {
        project.as_object_mut().unwrap().remove("credentials");
    }
    config["credentials_file"] = json!(policy);
    fs::write(&path, config.to_string()).unwrap();
    write_private_fixture(
        &policy,
        json!({"projects":[
            {"id":"alpha","credentials":[]},{"id":"beta","credentials":[]}
        ]})
        .to_string(),
    );
    let grants = root.join("grants.json");
    write_private_fixture(&accounts, r#"{"accounts":[]}"#);
    write_private_fixture(&grants, r#"{"alpha":"manage_read"}"#);
    let manage = |args: &[&str]| {
        Command::new(env!("CARGO_BIN_EXE_emda-server"))
            .arg("key-accounts")
            .arg(&path)
            .arg(&accounts)
            .args(args)
            .output()
            .unwrap()
    };
    let issued = manage(&["issue", "operator", "4102444800", grants.to_str().unwrap()]);
    assert!(issued.status.success());
    let token = String::from_utf8(issued.stdout).unwrap().trim().to_owned();
    assert_eq!(token.len(), 64);
    let listing = manage(&["list"]);
    assert!(listing.status.success());
    let listing = String::from_utf8(listing.stdout).unwrap();
    assert!(listing.contains("manage_read"));
    assert!(!listing.contains(&token));
    assert!(!listing.contains("token_sha256"));

    fs::write(root.join("ca.cnf"), "[req]\ndistinguished_name=dn\nprompt=no\nx509_extensions=ca\n[dn]\nCN=EMDA Test Management CA\n[ca]\nbasicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign\n").unwrap();
    fs::write(root.join("client.ext"), "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=clientAuth\n").unwrap();
    let openssl = |args: &[&str]| {
        assert!(
            Command::new("openssl")
                .current_dir(root)
                .args(args)
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status()
                .unwrap()
                .success()
        );
    };
    openssl(&[
        "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-config", "ca.cnf",
        "-keyout", "ca.key", "-out", "ca.pem",
    ]);
    openssl(&[
        "req",
        "-new",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-subj",
        "/CN=Gateway Client",
        "-keyout",
        "client.key",
        "-out",
        "client.csr",
    ]);
    openssl(&[
        "x509",
        "-req",
        "-in",
        "client.csr",
        "-CA",
        "ca.pem",
        "-CAkey",
        "ca.key",
        "-set_serial",
        "1",
        "-days",
        "1",
        "-extfile",
        "client.ext",
        "-out",
        "client.pem",
    ]);
    let generate_issuer = |kid: &str, file: &str| {
        openssl(&[
            "genpkey",
            "-algorithm",
            "RSA",
            "-pkeyopt",
            "rsa_keygen_bits:2048",
            "-out",
            file,
        ]);
        let modulus = Command::new("openssl")
            .current_dir(root)
            .args(["rsa", "-in", file, "-modulus", "-noout"])
            .output()
            .unwrap();
        assert!(modulus.status.success());
        let modulus = String::from_utf8(modulus.stdout).unwrap();
        let modulus = modulus.trim().strip_prefix("Modulus=").unwrap();
        let modulus: Vec<_> = (0..modulus.len())
            .step_by(2)
            .map(|offset| u8::from_str_radix(&modulus[offset..offset + 2], 16).unwrap())
            .collect();
        json!({"kid":kid,"alg":"RS256","kty":"RSA","use":"sig",
               "n":BASE64URL.encode(modulus),"e":"AQAB"})
    };
    let old_key = generate_issuer("issuer-1", "issuer.key");
    let new_key = generate_issuer("issuer-2", "next-issuer.key");
    assert_ne!(old_key["n"], new_key["n"]);
    let mut identities: Value = serde_json::from_slice(&fs::read(&accounts).unwrap()).unwrap();
    identities["federation"] = json!({
        "issuer":"https://issuer.example",
        "audience":"emda-management",
        "max_token_lifetime_seconds":600,
        "jwks":{"keys":[old_key]},
        "subjects":[{"sub":"tenant-user","client_id":"emda-web",
            "expires_unix_seconds":4102444800_u64,"projects":{"alpha":"manage_read"}}]
    });
    fs::write(&accounts, identities.to_string()).unwrap();
    write_private_fixture(
        &gateway,
        json!({
            "bind":"127.0.0.1:0","tls_cert":"cert.pem","tls_key":"key.pem","client_ca":"ca.pem",
            "max_connections":1,"timeout_ms":3000
        })
        .to_string(),
    );
    // A configured list must never turn into a gateway without revocation checks.
    let valid_gateway = fs::read(&gateway).unwrap();
    let mut invalid: Value = serde_json::from_slice(&valid_gateway).unwrap();
    fs::write(root.join("empty.der"), []).unwrap();
    fs::write(root.join("bad.der"), b"invalid").unwrap();
    fs::write(root.join("large.der"), vec![0; 1024 * 1024 + 1]).unwrap();
    for crl in [
        Value::Null,
        json!("missing.der"),
        json!("empty.der"),
        json!("bad.der"),
        json!("large.der"),
        json!("."),
    ] {
        invalid["client_crl"] = crl.clone();
        fs::write(&gateway, invalid.to_string()).unwrap();
        let mut child = Command::new(env!("CARGO_BIN_EXE_emda-server"))
            .arg("key-api-tls")
            .args([&path, &accounts, &policy, &gateway])
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        let deadline = std::time::Instant::now() + Duration::from_secs(5);
        while child.try_wait().unwrap().is_none() {
            if std::time::Instant::now() >= deadline {
                let _ = child.kill();
                let _ = child.wait();
                panic!("gateway did not reject client_crl {crl}");
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        let output = child.wait_with_output().unwrap();
        assert_eq!(output.status.code(), Some(1), "client_crl {crl}");
        assert!(output.stdout.is_empty(), "unexpected READY for {crl}");
        assert!(!output.stderr.is_empty());
    }
    fs::write(&gateway, valid_gateway).unwrap();
    let next = Fixture::new();
    let next_leaf = CertificateDer::from_pem_file(next.dir.path().join("cert.pem")).unwrap();
    let mut trust = fixture.tls.clone();
    trust.add(next_leaf.clone()).unwrap();
    let log = root.join("gateway.stderr");
    let running = Fixture::wait_ready(
        Command::new(env!("CARGO_BIN_EXE_emda-server"))
            .arg("key-api-tls")
            .args([&path, &accounts, &policy, &gateway])
            .stdout(Stdio::piped())
            .stderr(fs::File::create(&log).unwrap())
            .spawn()
            .unwrap(),
    );

    let connect = |with_cert, classical| {
        let mut provider = aws_lc_rs::default_provider();
        if classical {
            provider.kx_groups = vec![aws_lc_rs::kx_group::X25519];
        }
        let builder = ClientConfig::builder_with_provider(Arc::new(provider))
            .with_protocol_versions(&[&rustls::version::TLS13])
            .unwrap()
            .with_root_certificates(trust.clone());
        let config = if with_cert {
            builder
                .with_client_auth_cert(
                    vec![CertificateDer::from_pem_file(root.join("client.pem")).unwrap()],
                    PrivateKeyDer::from_pem_file(root.join("client.key")).unwrap(),
                )
                .unwrap()
        } else {
            builder.with_no_client_auth()
        };
        let socket = TcpStream::connect_timeout(&running.addr, Duration::from_secs(2)).unwrap();
        socket
            .set_read_timeout(Some(Duration::from_secs(3)))
            .unwrap();
        socket
            .set_write_timeout(Some(Duration::from_secs(3)))
            .unwrap();
        StreamOwned::new(
            ClientConnection::new(Arc::new(config), ServerName::try_from("localhost").unwrap())
                .unwrap(),
            socket,
        )
    };
    let body = |token: &str, project: &str| {
        json!({"account":"operator","token":token,"project":project,
        "operation":{"op":"list"}})
        .to_string()
    };
    let send = |stream: &mut StreamOwned<ClientConnection, TcpStream>, body: String| {
        stream.write_all(&(body.len() as u32).to_be_bytes())?;
        stream.write_all(body.as_bytes())?;
        stream.read_exact(&mut [0; 4])
    };
    // Test the classical-only peer first, with the single admission slot free.
    assert_handshake_refused(connect(true, true));
    let wait_for_slot = |with_cert| {
        let until = std::time::Instant::now() + Duration::from_secs(3);
        loop {
            let mut stream = connect(with_cert, false);
            if stream.conn.complete_io(&mut stream.sock).is_ok() {
                return stream;
            }
            assert!(
                std::time::Instant::now() < until,
                "gateway connection slot remained busy"
            );
            std::thread::sleep(Duration::from_millis(20));
        }
    };

    // Wait for the previous handshake to release the slot before testing mTLS.
    let mut anonymous = wait_for_slot(false);
    let err = anonymous.read_exact(&mut [0; 1]).unwrap_err();
    assert!(
        matches!(
            err.get_ref()
                .and_then(|e| e.downcast_ref::<rustls::Error>()),
            Some(rustls::Error::AlertReceived(
                rustls::AlertDescription::CertificateRequired
            ))
        ),
        "{err:?}"
    );
    drop(anonymous);
    let available = || wait_for_slot(true);
    let held = available();
    assert!(send(&mut connect(true, false), body(&token, "alpha")).is_err());
    let roundtrip = |mut stream: StreamOwned<ClientConnection, TcpStream>, request: String| {
        stream
            .write_all(&(request.len() as u32).to_be_bytes())
            .unwrap();
        stream.write_all(request.as_bytes()).unwrap();
        assert_eq!(
            stream.conn.negotiated_key_exchange_group().unwrap().name(),
            NamedGroup::X25519MLKEM768
        );
        response(&mut stream)
    };
    assert_eq!(
        roundtrip(held, body(&token, "alpha")),
        json!({"ok":true,"result":[]})
    );
    assert_eq!(
        roundtrip(available(), body(ADMIN, "alpha")),
        error("unauthorized")
    );
    assert_eq!(
        roundtrip(available(), body(&token, "beta")),
        error("forbidden")
    );
    let minted = roundtrip(available(), json!({"account":"operator","project":"alpha","token":token,
        "operation":{"op":"issue","id":"reader","role":"read","expires_unix_seconds":4102444700_u64}
    }).to_string());
    assert_eq!(minted["result"]["token"].as_str().unwrap().len(), 64);

    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs();
    let claims = json!({"iss":"https://issuer.example","aud":["emda-management"],
        "sub":"tenant-user","client_id":"emda-web","jti":"token-1","iat":now,"exp":now+300});
    let issue_token = |typ: &str, claims: &Value, kid: &str, alg: &str, file: &str| {
        let header = json!({"typ":typ,"alg":alg,"kid":kid});
        let signed = format!(
            "{}.{}",
            BASE64URL.encode(header.to_string()),
            BASE64URL.encode(claims.to_string())
        );
        let digest = match alg {
            "none" => return format!("{signed}."),
            "HS256" => {
                use hmac::{Hmac, Mac};
                let public = Command::new("openssl")
                    .current_dir(root)
                    .args(["rsa", "-in", file, "-pubout"])
                    .output()
                    .unwrap();
                assert!(public.status.success());
                let mut mac = Hmac::<sha2::Sha256>::new_from_slice(&public.stdout).unwrap();
                mac.update(signed.as_bytes());
                return format!("{signed}.{}", BASE64URL.encode(mac.finalize().into_bytes()));
            }
            "RS384" => "-sha384",
            "RS256" => "-sha256",
            _ => unreachable!(),
        };
        fs::write(root.join("token-input"), &signed).unwrap();
        let output = Command::new("openssl")
            .current_dir(root)
            .args(["dgst", digest, "-sign", file, "token-input"])
            .output()
            .unwrap();
        assert!(output.status.success());
        format!("{signed}.{}", BASE64URL.encode(output.stdout))
    };
    let oauth = |project: &str, token: &str| {
        json!({"project":project,"token":token,"operation":{"op":"list"}}).to_string()
    };
    let sign =
        |typ: &str, claims: &Value| issue_token(typ, claims, "issuer-1", "RS256", "issuer.key");
    let jwt = sign("at+jwt", &claims);
    assert!(send(&mut connect(false, false), oauth("alpha", &jwt)).is_err());
    assert_eq!(roundtrip(available(), oauth("alpha", &jwt))["ok"], true);
    assert_eq!(
        roundtrip(available(), oauth("beta", &jwt)),
        error("forbidden")
    );
    assert_eq!(
        roundtrip(available(), oauth("alpha", &sign("JWT", &claims))),
        error("unauthorized")
    );
    let (signed, signature) = jwt.rsplit_once('.').unwrap();
    let mut signature = BASE64URL.decode(signature).unwrap();
    signature[0] ^= 1;
    let tampered = format!("{signed}.{}", BASE64URL.encode(signature));
    assert_eq!(
        roundtrip(available(), oauth("alpha", &tampered)),
        error("unauthorized")
    );
    for (claim, invalid) in [
        ("iss", json!("https://other.example")),
        ("aud", json!("other")),
        ("sub", json!("unknown")),
        ("client_id", json!("other-client")),
        ("exp", json!(now)),
        ("nbf", json!(now + 600)),
        ("exp", json!(now + 601)),
    ] {
        let mut bad = claims.clone();
        bad[claim] = invalid;
        assert_eq!(
            roundtrip(available(), oauth("alpha", &sign("at+jwt", &bad))),
            error("unauthorized"),
            "{claim}"
        );
    }
    let issue = |role: &str, expiry| {
        json!({"project":"alpha","token":jwt,
        "operation":{"op":"issue","id":"federated-reader","role":role,
            "expires_unix_seconds":expiry}})
        .to_string()
    };
    assert_eq!(
        roundtrip(available(), issue("write", now + 120)),
        error("forbidden")
    );
    assert_eq!(
        roundtrip(available(), issue("read", now + 301)),
        error("invalid_request")
    );
    assert_eq!(roundtrip(available(), issue("read", now + 120))["ok"], true);

    // The gateway reads the accounts file for each request, without a TLS reload.
    let replace_issuers = |keys: Value| {
        let mut current: Value = serde_json::from_slice(&fs::read(&accounts).unwrap()).unwrap();
        current["federation"]["jwks"]["keys"] = keys;
        let staged = root.join("accounts.next");
        write_private_fixture(&staged, current.to_string());
        fs::rename(staged, &accounts).unwrap();
    };
    let next_token = |kid, alg| issue_token("at+jwt", &claims, kid, alg, "next-issuer.key");
    let replacement = next_token("issuer-2", "RS256");
    let list = |token: &str| roundtrip(available(), oauth("alpha", token));
    assert_eq!(list(&replacement), error("unauthorized"));
    replace_issuers(json!([old_key, new_key]));
    assert_eq!(list(&jwt)["ok"], true);
    assert_eq!(list(&replacement)["ok"], true);
    assert_eq!(
        list(&next_token("issuer-1", "RS256")),
        error("unauthorized")
    );
    replace_issuers(json!([new_key]));
    assert_eq!(list(&jwt), error("unauthorized"));
    assert_eq!(list(&next_token("unknown", "RS256")), error("unauthorized"));
    for alg in ["none", "RS384", "HS256"] {
        assert_eq!(
            list(&next_token("issuer-2", alg)),
            error("unauthorized"),
            "{alg}"
        );
    }
    let jwt = replacement;
    assert_eq!(list(&jwt)["ok"], true);
    assert_eq!(
        roundtrip(available(), oauth("beta", &jwt)),
        error("forbidden")
    );

    let reload = |message: &str| {
        use rustix::process::{Pid, Signal, kill_process};
        kill_process(
            Pid::from_raw(running.child.id() as i32).unwrap(),
            Signal::HUP,
        )
        .unwrap();
        let deadline = std::time::Instant::now() + Duration::from_secs(5);
        while !fs::read_to_string(&log).unwrap().contains(message) {
            assert!(
                std::time::Instant::now() < deadline,
                "missing gateway acknowledgement"
            );
            std::thread::sleep(Duration::from_millis(10));
        }
    };
    let original_leaf = CertificateDer::from_pem_file(root.join("cert.pem")).unwrap();
    fs::copy(next.dir.path().join("cert.pem"), root.join("cert.pem")).unwrap();
    reload("key API TLS reload failed");
    let held = available();
    assert_eq!(held.conn.peer_certificates().unwrap()[0], original_leaf);
    fs::copy(next.dir.path().join("key.pem"), root.join("key.pem")).unwrap();
    reload("key API TLS configuration reloaded");
    // A connection accepted before the swap can finish under the old identity.
    assert_eq!(roundtrip(held, body(&token, "alpha"))["ok"], true);
    let updated = available();
    assert_eq!(updated.conn.peer_certificates().unwrap()[0], next_leaf);
    assert_eq!(roundtrip(updated, body(&token, "alpha"))["ok"], true);
    assert!(!fs::read_to_string(&log).unwrap().contains(&token));

    assert!(manage(&["revoke", "operator"]).status.success());
    assert_eq!(
        roundtrip(available(), body(&token, "alpha")),
        error("unauthorized")
    );
    assert_eq!(roundtrip(available(), oauth("alpha", &jwt))["ok"], true);
    let listed = manage(&["federated-list"]);
    assert!(listed.status.success());
    let mut subject: Value = serde_json::from_slice(&listed.stdout).unwrap();
    assert_eq!(subject["sub"], "tenant-user");
    assert_eq!(subject["client_id"], "emda-web");
    assert!(
        manage(&["federated-revoke", "tenant-user", "emda-web"])
            .status
            .success()
    );
    assert_eq!(
        roundtrip(available(), oauth("alpha", &jwt)),
        error("unauthorized")
    );
    let subject_path = root.join("subject.json");
    let subject_args = ["federated-grant", subject_path.to_str().unwrap()];
    subject["projects"] = json!({"unknown":"list"});
    fs::write(&subject_path, subject.to_string()).unwrap();
    assert!(!manage(&subject_args).status.success());
    assert_eq!(
        roundtrip(available(), oauth("alpha", &jwt)),
        error("unauthorized")
    );
    subject["projects"] = json!({"beta":"list"});
    fs::write(&subject_path, subject.to_string()).unwrap();
    assert!(manage(&subject_args).status.success());
    assert_eq!(
        roundtrip(available(), oauth("alpha", &jwt)),
        error("forbidden")
    );
    assert_eq!(roundtrip(available(), oauth("beta", &jwt))["ok"], true);
    subject["projects"] = json!({"alpha":"list"});
    fs::write(&subject_path, subject.to_string()).unwrap();
    assert!(manage(&subject_args).status.success());
    assert_eq!(roundtrip(available(), oauth("alpha", &jwt))["ok"], true);
    assert_eq!(
        roundtrip(available(), oauth("beta", &jwt)),
        error("forbidden")
    );
}

#[test]
fn server_reopens_native_encrypted_project_and_keeps_plain_projects_compatible() {
    use std::fmt::Write as _;
    use std::os::unix::fs::PermissionsExt;

    let fixture = Fixture::new();
    let root = fixture.dir.path();
    let path = root.join("server.json");
    let key = root.join("store.key");
    fs::write(&key, [42_u8; 32]).unwrap();
    fs::set_permissions(&key, fs::Permissions::from_mode(0o600)).unwrap();
    let mut config: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    config["projects"][0]["store_key_file"] = json!(key);
    fs::write(&path, config.to_string()).unwrap();
    let server = fixture.start();
    let marker = b"alpha-native-encrypted-value";
    let mut value = String::with_capacity(marker.len() * 2);
    for byte in marker {
        write!(value, "{byte:02x}").unwrap();
    }
    let put = json!({"op":"kv_put","key":"secret","value_hex":value});
    let get = json!({"op":"kv_get","key":"secret"});
    assert_eq!(
        fixture.send(&server, "alpha", "admin", ADMIN, put.clone())["ok"],
        true
    );
    assert_eq!(
        fixture.send(&server, "beta", "admin", OTHER, put)["ok"],
        true
    );
    drop(server);
    for model in ["data", "sql"] {
        let log = fs::read(
            root.join("projects")
                .join("alpha")
                .join(model)
                .join("records.log"),
        )
        .unwrap();
        assert!(log.starts_with(b"EMDALAE1"));
        assert!(!log.windows(marker.len()).any(|part| part == marker));
    }
    let plain = fs::read(root.join("projects/beta/data/records.log")).unwrap();
    assert!(plain.windows(marker.len()).any(|part| part == marker));

    fs::write(&key, [43_u8; 32]).unwrap();
    let bad = launch(&path).wait_with_output().unwrap();
    assert!(!bad.status.success());
    fs::write(&key, [42_u8; 32]).unwrap();
    let server = fixture.start();
    assert_eq!(
        fixture.send(&server, "alpha", "admin", ADMIN, get)["result"],
        value
    );
}

#[test]
fn ingress_requires_hybrid_tls_before_forwarding_to_worker() {
    use rustls::pki_types::PrivateKeyDer;
    use rustls::{PeerIncompatible, ServerConfig, ServerConnection};
    use std::os::unix::{fs::PermissionsExt, net::UnixListener};
    use std::time::Instant;

    let edge = Fixture::new();
    let worker = Fixture::new();
    let root = edge.dir.path();
    let dir = root.join("router");
    fs::create_dir(&dir).unwrap();
    fs::set_permissions(&dir, fs::Permissions::from_mode(0o700)).unwrap();
    let socket = dir.join("s");
    let listener = UnixListener::bind(&socket).unwrap();
    listener.set_nonblocking(true).unwrap();
    let policy = root.join("policy.json");
    fs::write(
        &policy,
        json!({"projects":[{"id":"alpha","credentials":[
            credential("admin",ADMIN,"admin",u64::MAX)
        ]}]})
        .to_string(),
    )
    .unwrap();
    let cert = worker.dir.path().join("cert.pem");
    let config = root.join("ingress.json");
    fs::write(&config, json!({
        "bind":"127.0.0.1:0","tls_cert":root.join("cert.pem"),"tls_key":root.join("key.pem"),
        "max_connections":4,"timeout_ms":3000,"credentials_file":policy,"credentials_poll_ms":100,
        "projects":[{"id":"alpha","socket":socket,"server_name":"localhost","ca_file":cert}]
    }).to_string()).unwrap();
    let server = Fixture::wait_ready(
        Command::new(env!("CARGO_BIN_EXE_emda-server"))
            .arg("harbor-ingress")
            .arg(config)
            .stderr(fs::File::create(root.join("listener.log")).unwrap())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap(),
    );
    let request = json!({"version":1,"project":"alpha","credential":"admin","token":ADMIN,
        "operation":{"op":"kv_get","key":"check"}});
    let body = serde_json::to_vec(&request).unwrap();
    // Vary one property at a time, keeping the trusted leaf and hostname fixed.
    for (group, suite, rejection) in [
        (
            aws_lc_rs::kx_group::X25519,
            aws_lc_rs::cipher_suite::TLS13_AES_256_GCM_SHA384,
            Some(PeerIncompatible::NoKxGroupsInCommon),
        ),
        (
            aws_lc_rs::kx_group::X25519MLKEM768,
            aws_lc_rs::cipher_suite::TLS13_AES_128_GCM_SHA256,
            Some(PeerIncompatible::NoCipherSuitesInCommon),
        ),
        (
            aws_lc_rs::kx_group::X25519MLKEM768,
            aws_lc_rs::cipher_suite::TLS13_AES_256_GCM_SHA384,
            None,
        ),
    ] {
        let mut provider = aws_lc_rs::default_provider();
        provider.kx_groups = vec![group];
        provider.cipher_suites = vec![suite];
        let tls = ServerConfig::builder_with_provider(Arc::new(provider))
            .with_protocol_versions(&[&rustls::version::TLS13])
            .unwrap()
            .with_no_client_auth()
            .with_single_cert(
                vec![CertificateDer::from_pem_file(&cert).unwrap()],
                PrivateKeyDer::from_pem_file(worker.dir.path().join("key.pem")).unwrap(),
            )
            .unwrap();
        let mut client = edge.connection(&server, false);
        client
            .write_all(&(body.len() as u32).to_be_bytes())
            .unwrap();
        client.write_all(&body).unwrap();
        client.flush().unwrap();
        let deadline = Instant::now() + Duration::from_secs(3);
        let mut stream = loop {
            match listener.accept() {
                Ok((socket, _)) => break socket,
                Err(e)
                    if e.kind() == std::io::ErrorKind::WouldBlock && Instant::now() < deadline =>
                {
                    std::thread::sleep(Duration::from_millis(1))
                }
                Err(e) => panic!("worker accept: {e}"),
            }
        };
        stream.set_nonblocking(false).unwrap();
        stream
            .set_read_timeout(Some(Duration::from_secs(3)))
            .unwrap();
        stream
            .set_write_timeout(Some(Duration::from_secs(3)))
            .unwrap();
        let mut conn = ServerConnection::new(Arc::new(tls)).unwrap();
        let handshake = conn.complete_io(&mut stream);
        if let Some(reason) = rejection {
            let err = handshake.unwrap_err();
            assert_eq!(
                err.get_ref()
                    .and_then(|e| e.downcast_ref::<rustls::Error>()),
                Some(&rustls::Error::PeerIncompatible(reason))
            );
            drop(stream);
            assert_eq!(response(&mut client), error("unavailable"));
        } else {
            handshake.unwrap();
            let mut upstream = StreamOwned::new(conn, stream);
            assert_eq!(response(&mut upstream), request);
            let reply = br#"{"ok":true,"result":"ff"}"#;
            upstream
                .write_all(&(reply.len() as u32).to_be_bytes())
                .unwrap();
            upstream.write_all(reply).unwrap();
            upstream.flush().unwrap();
            assert_eq!(response(&mut client), json!({"ok":true,"result":"ff"}));
        }
    }
    // Credential parsing and TLS replacement have independent outcomes.
    fs::write(policy, b"invalid").unwrap();
    let replacement = Fixture::new();
    replace_listener_identity(&edge, &replacement, &server);
    assert!(
        fs::read_to_string(root.join("listener.log"))
            .unwrap()
            .contains("credential reload rejected; ingress access disabled")
    );
}

fn replace_listener_identity(original: &Fixture, next: &Fixture, server: &Running) {
    use rustix::process::{Pid, Signal, kill_process};
    let root = original.dir.path();
    let reload = |message: &str| {
        kill_process(
            Pid::from_raw(server.child.id() as i32).unwrap(),
            Signal::HUP,
        )
        .unwrap();
        let deadline = std::time::Instant::now() + Duration::from_secs(3);
        while !fs::read_to_string(root.join("listener.log"))
            .unwrap()
            .contains(message)
        {
            assert!(
                std::time::Instant::now() < deadline,
                "missing TLS reload result"
            );
            std::thread::sleep(Duration::from_millis(10));
        }
    };
    let handshake = |fixture: &Fixture| {
        let mut connection = fixture.connection(server, false);
        connection.conn.complete_io(&mut connection.sock)
    };
    fs::copy(next.dir.path().join("cert.pem"), root.join("cert.pem")).unwrap();
    reload("listener TLS reload failed");
    handshake(original).unwrap();
    fs::copy(next.dir.path().join("key.pem"), root.join("key.pem")).unwrap();
    reload("listener TLS configuration reloaded");
    handshake(next).unwrap();
    assert_eq!(
        handshake(original).unwrap_err().kind(),
        std::io::ErrorKind::InvalidData
    );
    assert_handshake_refused(next.connection(server, true));
}

#[test]
fn tls_leaf_rotation_preserves_hybrid_policy_and_rejects_retired_trust() {
    let mut original = Fixture::new();
    let next = Fixture::with_certificate_key(&[
        "ec",
        "-pkeyopt",
        "ec_paramgen_curve:prime256v1",
        "-pkeyopt",
        "ec_param_enc:named_curve",
    ]);
    let config = original.dir.path().join("server.json");
    let mut settings: Value = serde_json::from_slice(&fs::read(&config).unwrap()).unwrap();
    let read = |fixture: &Fixture, server: &Running| {
        assert_eq!(
            fixture.send(
                server,
                "alpha",
                "admin",
                ADMIN,
                json!({"op":"kv_get","key":"rotate"})
            ),
            json!({"ok":true,"result":"cafe"})
        );
    };
    let reject = |fixture: &Fixture, server: &Running| {
        let mut client = fixture.connection(server, false);
        let err = client.conn.complete_io(&mut client.sock).unwrap_err();
        assert!(
            matches!(
                err.get_ref()
                    .and_then(|e| e.downcast_ref::<rustls::Error>()),
                Some(rustls::Error::InvalidCertificate(_))
            ),
            "{err:?}"
        );
    };
    use database_engine::remote::{Client, ClientOptions, Operation};
    let old = Fixture::wait_ready(
        Command::new(env!("CARGO_BIN_EXE_emda-server"))
            .arg(&config)
            .stdout(Stdio::piped())
            .stderr(fs::File::create(original.dir.path().join("listener.log")).unwrap())
            .spawn()
            .unwrap(),
    );
    assert_eq!(
        original.send(
            &old,
            "alpha",
            "admin",
            ADMIN,
            json!({"op":"kv_put","key":"rotate","value_hex":"cafe"})
        )["ok"],
        true
    );
    reject(&next, &old);
    let client = |fixture: &Fixture| {
        Client::with_ca_pem(
            ClientOptions {
                address: old.addr,
                server_name: "localhost".into(),
                project: "alpha".into(),
                credential: "admin".into(),
                token: ADMIN.into(),
                timeout: Duration::from_secs(3),
            },
            fixture.dir.path().join("cert.pem"),
        )
        .unwrap()
    };
    let get = Operation::KvGet { key: "rotate" };
    let initial = client(&original);
    let mut session = initial.open_session().unwrap();
    assert_eq!(session.request(&get).unwrap(), "cafe");
    replace_listener_identity(&original, &next, &old);
    assert_eq!(session.request(&get).unwrap(), "cafe");
    assert_eq!(
        client(&next).open_session().unwrap().request(&get).unwrap(),
        "cafe"
    );
    drop(session);
    let retired = original.tls.clone();
    original
        .tls
        .add(CertificateDer::from_pem_file(next.dir.path().join("cert.pem")).unwrap())
        .unwrap();
    read(&original, &old);
    drop(old);

    settings["tls_key"] = json!(next.dir.path().join("key.pem"));
    settings["tls_cert"] = json!(next.dir.path().join("cert.pem"));
    fs::write(config, settings.to_string()).unwrap();
    let rotated = original.start();
    read(&original, &rotated);
    read(&next, &rotated);
    original.tls = retired;
    reject(&original, &rotated);
    assert_handshake_refused(next.connection(&rotated, true));
}
