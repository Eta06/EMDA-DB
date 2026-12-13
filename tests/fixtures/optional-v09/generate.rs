//! Generates the frozen v0.9.0 packed SQL and fixed KV shard fixtures.
//! Run inside an export of v0.9.0 (`dc6ed8e4`) with `--features server,packed-sql`.
//! See README.md for reproduction steps.

#[path = "../tests/fixtures/optional-v09/workload.rs"]
mod workload;

use database_engine::kv_shard::{
    ReshardCheckpoint, ReshardCutoverSource, ReshardOptions, cutover_checkpoints,
    prepare_checkpoints,
};
use database_engine::backup_encrypted_project;
use sha2::{Digest, Sha256};
use std::fs;
use std::path::Path;
use zeroize::Zeroizing;

fn sha256_file(path: &Path) -> String {
    format!("{:x}", Sha256::digest(fs::read(path).unwrap()))
}

fn copy_store(src: &Path, dst: &Path) {
    fs::create_dir_all(dst).unwrap();
    for name in ["records.log", "commit.state", "store.lock"] {
        fs::copy(src.join(name), dst.join(name)).unwrap();
    }
}

fn main() {
    let mut args = std::env::args().skip(1);
    let out = std::path::PathBuf::from(args.next().expect("OUT_DIR"));
    fs::create_dir_all(&out).unwrap();

    let work = tempfile::tempdir().unwrap();
    let root = work.path().canonicalize().unwrap();

    // 1. Packed SQL store + EMDASPK1 projection.
    let packed_root = root.join("packed");
    fs::create_dir(&packed_root).unwrap();
    workload::packed::write(&packed_root);
    workload::packed::check_attached(
        &packed_root.join("packed-sql"),
        &packed_root.join(workload::packed::PACKED_FILE),
        false,
    );
    fs::copy(
        packed_root.join("packed-sql/records.log"),
        out.join("packed-sql.log"),
    )
    .unwrap();
    fs::copy(
        packed_root.join("packed-sql/commit.state"),
        out.join("packed-sql.state"),
    )
    .unwrap();
    fs::copy(
        packed_root.join(workload::packed::PACKED_FILE),
        out.join("events.pack"),
    )
    .unwrap();

    // Measure v0.9.0 advanced packed SQL log digest.
    let packed_adv = root.join("packed-advanced");
    copy_store(&packed_root.join("packed-sql"), &packed_adv);
    workload::packed::advance(&packed_adv);
    workload::packed::check_attached(
        &packed_adv,
        &packed_root.join(workload::packed::PACKED_FILE),
        true,
    );
    println!(
        "ADVANCED_PACKED_SQL={}",
        sha256_file(&packed_adv.join("records.log"))
    );

    // 2. Fixed KV shard pair (2 shards, layout "events-v1").
    let shard_root = root.join("shards");
    fs::create_dir(&shard_root).unwrap();
    workload::shards::write(&shard_root);
    workload::shards::check(&shard_root, false);
    for index in 0..workload::shards::SHARD_COUNT {
        let dir = shard_root.join(format!("shard-{index:03}/data"));
        fs::copy(dir.join("records.log"), out.join(format!("shard{index}.log"))).unwrap();
        fs::copy(
            dir.join("commit.state"),
            out.join(format!("shard{index}.state")),
        )
        .unwrap();
    }

    // Measure v0.9.0 advanced shard log digests.
    let shard_adv = root.join("shards-advanced");
    for index in 0..workload::shards::SHARD_COUNT {
        let src = shard_root.join(format!("shard-{index:03}"));
        let dst = shard_adv.join(format!("shard-{index:03}"));
        copy_store(&src.join("data"), &dst.join("data"));
        copy_store(&src.join("sql"), &dst.join("sql"));
    }
    workload::shards::advance(&shard_adv);
    workload::shards::check(&shard_adv, true);
    for index in 0..workload::shards::SHARD_COUNT {
        println!(
            "ADVANCED_SHARD{index}={}",
            sha256_file(&shard_adv.join(format!("shard-{index:03}/data/records.log")))
        );
    }

    // 3. Authentic v0.9.0 retired source shard witness produced by cutover_checkpoints.
    let cutover_root = root.join("cutover");
    let sources_dir = cutover_root.join("sources");
    let checkpoints_dir = cutover_root.join("checkpoints");
    fs::create_dir_all(&checkpoints_dir).unwrap();
    let archive_key = [71_u8; 32];
    let dest_key = [72_u8; 32];
    let mut checkpoints = Vec::new();
    let mut cutover_sources = Vec::new();
    for index in 0..workload::shards::SHARD_COUNT {
        let src = shard_root.join(format!("shard-{index:03}"));
        let dst = sources_dir.join(format!("shard-{index:03}"));
        copy_store(&src.join("data"), &dst.join("data"));
        copy_store(&src.join("sql"), &dst.join("sql"));
        let cp_dir = checkpoints_dir.join(format!("shard-{index:03}"));
        backup_encrypted_project(&dst, &cp_dir, &archive_key, None, Default::default()).unwrap();
        checkpoints.push(ReshardCheckpoint {
            directory: cp_dir,
            archive_key: Zeroizing::new(archive_key),
        });
        cutover_sources.push(ReshardCutoverSource {
            index,
            directory: dst,
            store_key: None,
            archive_key: Zeroizing::new(archive_key),
        });
    }
    let options = ReshardOptions {
        source_layout: workload::shards::LAYOUT.into(),
        destination_layout: "events-v2".into(),
        destination_shards: 3,
        max_log_bytes_per_shard: 65_536,
        max_live_keys_per_shard: 100,
        max_live_key_bytes_per_shard: 65_536,
    };
    let prepared = cutover_root.join("prepared");
    let destination = cutover_root.join("destination");
    prepare_checkpoints(checkpoints, &prepared, &options, &dest_key, 1 << 20).unwrap();
    cutover_checkpoints(&prepared, cutover_sources, &destination, &options, &dest_key).unwrap();
    fs::copy(
        sources_dir.join("shard-000/data/records.log"),
        out.join("shard0-retired.log"),
    )
    .unwrap();
    fs::copy(
        sources_dir.join("shard-000/data/commit.state"),
        out.join("shard0-retired.state"),
    )
    .unwrap();

    // Write sorted SHA256SUMS.
    let names = [
        "events.pack",
        "packed-sql.log",
        "packed-sql.state",
        "shard0-retired.log",
        "shard0-retired.state",
        "shard0.log",
        "shard0.state",
        "shard1.log",
        "shard1.state",
    ];
    let sums: String = names
        .iter()
        .map(|name| format!("{}  {name}\n", sha256_file(&out.join(name))))
        .collect();
    fs::write(out.join("SHA256SUMS"), &sums).unwrap();
    print!("{sums}");
}
