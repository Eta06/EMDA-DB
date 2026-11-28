//! Operator commands for preparing a new fixed KV layout.

use database_engine::kv_shard::{
    self, ReshardAdvance, ReshardCheckpoint, ReshardOptions, ReshardSource,
};
use serde::Deserialize;
use std::ffi::OsString;
use std::path::{Path, PathBuf};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Plan {
    sources: Vec<Source>,
    options: ReshardOptions,
    destination_store_key_file: Option<PathBuf>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Source {
    project_dir: PathBuf,
    store_key_file: Option<PathBuf>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CheckpointPlan {
    sources: Vec<Checkpoint>,
    options: ReshardOptions,
    destination_store_key_file: PathBuf,
    max_scan_bytes_per_store: u64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Checkpoint {
    checkpoint_directory: PathBuf,
    archive_key_file: PathBuf,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct AdvancePlan {
    base_layout_directory: PathBuf,
    sources: Vec<Advance>,
    options: ReshardOptions,
    destination_store_key_file: PathBuf,
    max_scan_bytes_per_store: u64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Advance {
    index: u16,
    base_checkpoint_directory: PathBuf,
    checkpoint_directory: PathBuf,
    archive_key_file: PathBuf,
}

pub fn run(args: &[OsString]) -> Result<(), Box<dyn std::error::Error>> {
    let [plan, destination] = args else {
        return Err("usage: emda-server kv-reshard <plan.json> <destination>".into());
    };
    let plan: Plan = super::read_json_file(Path::new(plan))?;
    plan.options.validate()?;
    if !(2..=256).contains(&plan.sources.len()) {
        return Err("KV reshard requires 2 to 256 source projects".into());
    }
    let key = plan
        .destination_store_key_file
        .as_deref()
        .map(super::encrypted_backup::load_key)
        .transpose()?;
    let mut sources = Vec::with_capacity(plan.sources.len());
    for source in plan.sources {
        super::project::ensure_private_directory(&source.project_dir)?;
        for store in ["data", "sql"] {
            super::project::validate_project_store(&source.project_dir.join(store))?;
        }
        let key = source
            .store_key_file
            .as_deref()
            .map(super::encrypted_backup::load_key)
            .transpose()?;
        sources.push(ReshardSource {
            directory: source.project_dir,
            key,
        });
    }
    let keys = kv_shard::prepare(
        sources,
        Path::new(destination),
        &plan.options,
        key.as_deref(),
    )?;
    report(&plan.options, keys);
    Ok(())
}

pub fn run_checkpoints(args: &[OsString]) -> Result<(), Box<dyn std::error::Error>> {
    let [plan, destination] = args else {
        return Err("usage: emda-server kv-reshard-checkpoints <plan.json> <destination>".into());
    };
    let plan: CheckpointPlan = super::read_json_file(Path::new(plan))?;
    plan.options.validate()?;
    if !(2..=256).contains(&plan.sources.len()) {
        return Err("KV reshard requires 2 to 256 source checkpoints".into());
    }
    let key = super::encrypted_backup::load_key(&plan.destination_store_key_file)?;
    let mut checkpoints = Vec::with_capacity(plan.sources.len());
    for source in plan.sources {
        super::project::ensure_private_directory(&source.checkpoint_directory)?;
        checkpoints.push(ReshardCheckpoint {
            directory: source.checkpoint_directory,
            archive_key: super::encrypted_backup::load_key(&source.archive_key_file)?,
        });
    }
    let keys = kv_shard::prepare_checkpoints(
        checkpoints,
        Path::new(destination),
        &plan.options,
        &key,
        plan.max_scan_bytes_per_store,
    )?;
    report(&plan.options, keys);
    Ok(())
}

fn report(options: &ReshardOptions, keys: u64) {
    println!(
        "{}",
        serde_json::json!({
            "layout": options.destination_layout,
            "shards": options.destination_shards,
            "keys": keys,
        })
    );
}

pub fn run_advance(args: &[OsString]) -> Result<(), Box<dyn std::error::Error>> {
    let [plan, destination] = args else {
        return Err("usage: emda-server kv-reshard-catch-up <plan.json> <destination>".into());
    };
    let plan: AdvancePlan = super::read_json_file(Path::new(plan))?;
    plan.options.validate()?;
    if !(2..=256).contains(&plan.sources.len()) {
        return Err("KV reshard requires 2 to 256 source checkpoints".into());
    }
    super::project::ensure_private_directory(&plan.base_layout_directory)?;
    for index in 0..plan.options.destination_shards {
        let shard = plan.base_layout_directory.join(format!("shard-{index:03}"));
        super::project::ensure_private_directory(&shard)?;
        for store in ["data", "sql"] {
            super::project::validate_project_store(&shard.join(store))?;
        }
    }
    let key = super::encrypted_backup::load_key(&plan.destination_store_key_file)?;
    let mut advances = Vec::with_capacity(plan.sources.len());
    for source in plan.sources {
        super::project::ensure_private_directory(&source.base_checkpoint_directory)?;
        super::project::ensure_private_directory(&source.checkpoint_directory)?;
        advances.push(ReshardAdvance {
            index: source.index,
            base_directory: source.base_checkpoint_directory,
            head_directory: source.checkpoint_directory,
            archive_key: super::encrypted_backup::load_key(&source.archive_key_file)?,
        });
    }
    let changes = kv_shard::advance_checkpoints(
        &plan.base_layout_directory,
        advances,
        Path::new(destination),
        &plan.options,
        &key,
        plan.max_scan_bytes_per_store,
    )?;
    println!(
        "{}",
        serde_json::json!({
            "layout": plan.options.destination_layout,
            "shards": plan.options.destination_shards,
            "changes": changes,
        })
    );
    Ok(())
}
