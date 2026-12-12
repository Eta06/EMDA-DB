//! Isolate one large conditional read from fixture creation in a fresh process.
fn main() {
    use database_engine::{CheckpointStore, Store};
    use sha2::{Digest, Sha256};
    use std::path::PathBuf;
    let mut args = std::env::args_os().skip(1);
    let directory = PathBuf::from(args.next().unwrap());
    let mode = args.next().unwrap().into_string().unwrap();
    let log = directory.join("store");
    let base = directory.join("base");
    let metadata = directory.join("digests");
    if mode == "prepare" {
        std::fs::create_dir(&directory).unwrap();
        let store = Store::open(log).unwrap();
        let value = vec![0x65; 16 * 1024 * 1024];
        store.put(b"large", &value).unwrap();
        let mut hashes = store.checkpoint_to(base).unwrap().to_vec();
        hashes.extend_from_slice(&Sha256::digest(&value));
        std::fs::write(metadata, hashes).unwrap();
        return;
    }
    let hashes = std::fs::read(metadata).unwrap();
    let (profile, path) = mode.split_once('-').unwrap();
    macro_rules! measure {
        ($store:expr) => {{
            let store = $store;
            store
                .transaction_with_read_set(|tx| {
                    let digest: [u8; 32] = match path {
                        "copy" => Sha256::digest(tx.get(b"large")?.unwrap()).into(),
                        "stream" => tx.get_sha256(b"large")?.unwrap(),
                        _ => panic!("expected copy or stream"),
                    };
                    assert_eq!(digest, hashes[32..]);
                    Ok(())
                })
                .unwrap();
        }};
    }
    match profile {
        "ordinary" => measure!(Store::open(log).unwrap()),
        "checkpoint" => {
            measure!(CheckpointStore::open(log, base, hashes[..32].try_into().unwrap()).unwrap())
        }
        _ => panic!("expected ordinary or checkpoint"),
    }
}
