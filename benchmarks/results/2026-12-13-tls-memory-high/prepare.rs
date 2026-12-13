use database_engine::{BatchOperation, CheckpointStore, Store};
use std::path::Path;

fn main() -> std::io::Result<()> {
    let args = std::env::args().collect::<Vec<_>>();
    let root = Path::new(&args[2]);
    let store = root.join("store");
    assert_eq!(args[3], "1000000");
    match args[4].as_str() {
        "prepare" => {
            let db = Store::open(&store)?;
            for start in (0_u64..1_000_000).step_by(1000) {
                let pairs: Vec<_> = (start..start + 1000)
                    .map(|i| {
                        let mut v = [(i % 251) as u8; 64];
                        v[..8].copy_from_slice(&i.to_be_bytes());
                        (format!("K{i:015}"), v)
                    })
                    .collect();
                let batch: Vec<_> = pairs
                    .iter()
                    .map(|(k, v)| BatchOperation::Put {
                        key: k.as_bytes(),
                        value: v,
                    })
                    .collect();
                db.write_batch(&batch)?;
            }
            let base = root.join("initial.checkpoint");
            let digest = db.checkpoint_to(&base)?;
            drop(db);
            CheckpointStore::open(&store, &base, &digest)?
                .rollover_managed(root.join("managed.checkpoint"))?;
        }
        "reclaim" => {
            let db = CheckpointStore::open_managed_with_deltas(&store)?;
            db.set_delta_quota(Some(4 << 30))?;
            let (_, report) = db
                .reclaim_delta(&root.join("store.reclaim"), 0)
                .map_err(|(_, e)| e)?;
            assert_eq!(report.live_keys, 1_000_000);
        }
        _ => panic!("unexpected phase"),
    }
    println!("{} complete", args[4]);
    Ok(())
}
