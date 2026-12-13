//! Loopback probe for scripts/sdk_upgrade_matrix.py. Read credentials on stdin.
use database_engine::remote::{Client, ClientOptions, Error, Operation};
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
            credential: "operator".into(),
            token: input["token"].as_str().unwrap().into(),
            timeout: Duration::from_secs(5),
        },
        Path::new(input["ca"].as_str().unwrap()),
    )
    .unwrap();
    let key = "new/🐈";
    let keys = [key, "missing", "empty", key];
    let mut session = client.open_session().unwrap();
    let result = session.kv_get_many(&keys);
    let get = Operation::KvGet { key };
    if input["batch"].as_bool().unwrap() {
        assert_eq!(
            result.unwrap(),
            [Some(vec![0, 255]), None, Some(vec![]), Some(vec![0, 255])]
        );
        assert_eq!(session.request(&get).unwrap(), "00ff");
    } else {
        assert!(matches!(result, Err(Error::Server(code)) if code == "invalid_request"));
        assert!(matches!(session.request(&get), Err(Error::Connect(_))));
        assert_eq!(client.request(&get).unwrap(), "00ff");
    }
    drop(session);
    let mut writer = client.open_session().unwrap();
    let result = writer.kv_put_many(&[("rust/existing", &[0, 255]), ("rust/new", b"")]);
    if input["batch"].as_bool().unwrap() {
        result.unwrap();
        assert_eq!(
            writer.kv_get_many(&["rust/existing", "rust/new"]).unwrap(),
            [Some(vec![0, 255]), Some(vec![])]
        );
        println!("atomic put accepted");
    } else {
        assert!(matches!(result, Err(Error::Server(code)) if code == "invalid_request"));
        assert!(matches!(writer.request(&get), Err(Error::Connect(_))));
        println!("atomic put rejected");
    }
}
