//! Offline operator command for preparing a new fixed KV layout.

use database_engine::kv_shard::{self, ReshardOptions, ReshardSource};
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
    println!(
        "{}",
        serde_json::json!({
            "layout": plan.options.destination_layout,
            "shards": plan.options.destination_shards,
            "keys": keys,
        })
    );
    Ok(())
}
