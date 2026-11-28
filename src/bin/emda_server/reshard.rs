//! Operator commands for preparing a new fixed KV layout.

use database_engine::kv_shard::{
    self, DistributedActivation, FreezeReceipt, RemoteSource, ReshardAdvance, ReshardCheckpoint,
    ReshardCutoverSource, ReshardOptions, ReshardSource,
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

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CutoverPlan {
    prepared_layout_directory: PathBuf,
    sources: Vec<CutoverSource>,
    options: ReshardOptions,
    destination_store_key_file: PathBuf,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CutoverSource {
    index: u16,
    project_dir: PathBuf,
    store_key_file: Option<PathBuf>,
    archive_key_file: PathBuf,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RetirementPlan {
    project: String,
    source: CutoverSource,
    freeze_receipt_file: PathBuf,
    activation_id: String,
    options: ReshardOptions,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ActivationPlan {
    prepared_layout_directory: PathBuf,
    transition_id: String,
    sources: Vec<ActivationSource>,
    options: ReshardOptions,
    destination_store_key_file: PathBuf,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ActivationSource {
    index: u16,
    project: String,
    archive_key_file: PathBuf,
    freeze_receipt_file: PathBuf,
    retirement_receipt_file: PathBuf,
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
        validate_shard(&source.project_dir)?;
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
        validate_shard(&shard)?;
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

pub fn run_cutover(args: &[OsString]) -> Result<(), Box<dyn std::error::Error>> {
    let [plan, destination] = args else {
        return Err("usage: emda-server kv-reshard-cutover <plan.json> <destination>".into());
    };
    let plan: CutoverPlan = super::read_json_file(Path::new(plan))?;
    plan.options.validate()?;
    if !(2..=256).contains(&plan.sources.len()) {
        return Err("KV cutover requires 2 to 256 authoritative source projects".into());
    }
    super::project::ensure_private_directory(&plan.prepared_layout_directory)?;
    for index in 0..plan.options.destination_shards {
        validate_shard(
            &plan
                .prepared_layout_directory
                .join(format!("shard-{index:03}")),
        )?;
    }
    let key = super::encrypted_backup::load_key(&plan.destination_store_key_file)?;
    let mut sources = Vec::with_capacity(plan.sources.len());
    for source in plan.sources {
        validate_shard(&source.project_dir)?;
        sources.push(ReshardCutoverSource {
            index: source.index,
            directory: source.project_dir,
            store_key: source
                .store_key_file
                .as_deref()
                .map(super::encrypted_backup::load_key)
                .transpose()?,
            archive_key: super::encrypted_backup::load_key(&source.archive_key_file)?,
        });
    }
    kv_shard::cutover_checkpoints(
        &plan.prepared_layout_directory,
        sources,
        Path::new(destination),
        &plan.options,
        &key,
    )?;
    println!(
        "{}",
        serde_json::json!({
            "layout": plan.options.destination_layout,
            "shards": plan.options.destination_shards,
            "status": "cutover",
        })
    );
    Ok(())
}

fn validate_shard(directory: &Path) -> std::io::Result<()> {
    super::project::ensure_private_directory(directory)?;
    for store in ["data", "sql"] {
        super::project::validate_project_store(&directory.join(store))?;
    }
    Ok(())
}

pub fn run_retire(args: &[OsString]) -> Result<(), Box<dyn std::error::Error>> {
    let [plan] = args else {
        return Err("usage: emda-server kv-reshard-retire <plan.json>".into());
    };
    let plan: RetirementPlan = super::read_json_file(Path::new(plan))?;
    super::project::validate_id(&plan.project)?;
    let freeze: FreezeReceipt = super::read_json_file(&plan.freeze_receipt_file)?;
    let source = plan.source;
    validate_shard(&source.project_dir)?;
    let receipt = kv_shard::retire_remote_source(
        ReshardCutoverSource {
            index: source.index,
            directory: source.project_dir,
            store_key: source
                .store_key_file
                .as_deref()
                .map(super::encrypted_backup::load_key)
                .transpose()?,
            archive_key: super::encrypted_backup::load_key(&source.archive_key_file)?,
        },
        &plan.project,
        freeze,
        decode_id(&plan.activation_id)?,
        &plan.options,
    )?;
    println!("{}", serde_json::to_string(&receipt)?);
    Ok(())
}

pub fn run_activate(args: &[OsString], begin: bool) -> Result<(), Box<dyn std::error::Error>> {
    let [plan, destination] = args else {
        return Err(
            "usage: emda-server kv-reshard-intent|kv-reshard-activate <plan.json> <destination>"
                .into(),
        );
    };
    let plan: ActivationPlan = super::read_json_file(Path::new(plan))?;
    plan.options.validate()?;
    if !(2..=256).contains(&plan.sources.len()) {
        return Err("KV activation requires 2 to 256 authoritative sources".into());
    }
    super::project::ensure_private_directory(&plan.prepared_layout_directory)?;
    for index in 0..plan.options.destination_shards {
        validate_shard(
            &plan
                .prepared_layout_directory
                .join(format!("shard-{index:03}")),
        )?;
    }
    let key = super::encrypted_backup::load_key(&plan.destination_store_key_file)?;
    let activation = DistributedActivation {
        prepared: &plan.prepared_layout_directory,
        destination: Path::new(destination),
        transition: decode_id(&plan.transition_id)?,
        options: &plan.options,
        key: &key,
    };
    let count = plan.sources.len();
    let mut indexes = [false; 256];
    let mut frozen = Vec::new();
    let mut retired = Vec::new();
    for source in plan.sources {
        super::project::validate_id(&source.project)?;
        let index = usize::from(source.index);
        if index >= count || std::mem::replace(&mut indexes[index], true) {
            return Err("KV activation requires every source index exactly once".into());
        }
        let key = super::encrypted_backup::load_key(&source.archive_key_file)?;
        if begin {
            frozen.push(RemoteSource {
                index: source.index,
                project: source.project,
                archive_key: key,
                receipt: super::read_json_file(&source.freeze_receipt_file)?,
            });
        } else {
            retired.push(RemoteSource {
                index: source.index,
                project: source.project,
                archive_key: key,
                receipt: super::read_json_file(&source.retirement_receipt_file)?,
            });
        }
    }
    if begin {
        let id = activation.begin(frozen)?;
        println!("{}", super::protocol::hex(&id));
    } else {
        activation.publish(retired)?;
        println!(
            "{}",
            serde_json::json!({"layout": plan.options.destination_layout,
                       "shards": plan.options.destination_shards, "status": "activated"})
        );
    }
    Ok(())
}

fn decode_id(value: &str) -> Result<[u8; 32], Box<dyn std::error::Error>> {
    super::protocol::from_hex(value)
        .and_then(|id| id.try_into().ok())
        .filter(|id| id != &[0; 32])
        .ok_or_else(|| "expected a nonzero 32-byte hexadecimal migration identity".into())
}
