//! Retire authoritative source logs before publishing their sealed successor.

use super::{
    CheckpointBoundary, KvShard, Proof, ReshardOptions, copy_sealed_targets, hex_digest, invalid,
    make_targets, open_shard_stores, proof_mac, publish_reshard, read_plan_proof, seal_targets,
};
use crate::backup::encrypted::project::sign_checkpoint_members;
use crate::kv_shard::WITNESS;
use crate::{Store, backup, directory, record, staging::Stage};
use hmac::{Hmac, Mac};
use sha2::{Digest, Sha256};
use std::fs::{File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use zeroize::Zeroizing;

mod distributed;
pub use distributed::{
    DistributedActivation, RemoteSource, RetirementReceipt, retire_remote_source,
};

const RECEIPT: &str = "reshard-cutover.receipt";

/// A sole authoritative source project, available to the operator under the
/// same exclusive store locks that its server uses.
pub struct ReshardCutoverSource {
    pub index: u16,
    pub directory: PathBuf,
    pub store_key: Option<Zeroizing<[u8; 32]>>,
    pub archive_key: Zeroizing<[u8; 32]>,
}

/// Verifies the sealed generation still covers every acknowledged source
/// write, then retires each source before publishing the servable layout.
///
/// All old workers must stay drained across failure and retry. The operator
/// must use the sole authoritative paths, never backup copies or replicas.
/// An interrupted cutover must be retried with the same generation and
/// destination. Existing source data is retained, with a retired witness.
pub fn cutover_checkpoints(
    prepared: &Path,
    mut sources: Vec<ReshardCutoverSource>,
    destination: &Path,
    options: &ReshardOptions,
    key: &[u8; 32],
) -> io::Result<()> {
    options.validate()?;
    if !(2..=256).contains(&sources.len()) {
        return Err(invalid("KV cutover requires a complete source layout"));
    }
    let parent = backup::parent_directory(destination)?;
    let resolved = std::fs::canonicalize(parent)?
        .join(destination.file_name().expect("validated destination name"));
    for source in
        std::iter::once(prepared).chain(sources.iter().map(|source| source.directory.as_path()))
    {
        let source = std::fs::canonicalize(source)?;
        if resolved.starts_with(&source) || source.starts_with(&resolved) {
            return Err(invalid(
                "KV cutover destination overlaps a source or prepared layout",
            ));
        }
    }
    let proof = read_plan_proof(prepared, options, sources.len(), key)?;
    let id = cutover_id(&proof, &resolved, key)?;
    let stage = match destination.symlink_metadata() {
        Err(error) if error.kind() == io::ErrorKind::NotFound => Some(Stage::directory(parent)?),
        Ok(metadata) if metadata.is_dir() => {
            verify_receipt(destination, &id)?;
            None
        }
        Ok(_) => return Err(invalid("KV cutover destination already exists")),
        Err(error) => return Err(error),
    };
    let prepared_locks = if let Some(stage) = &stage {
        let targets = make_targets(stage, options, Some(key))?;
        let locks = copy_sealed_targets(prepared, &proof, &targets, options, key)?;
        seal_targets(targets, options, key)?;
        write_receipt(stage.path(), &id)?;
        locks
    } else {
        Vec::new()
    };

    sources.sort_unstable_by_key(|source| source.index);
    let count = sources.len() as u16;
    let mut locked = Vec::with_capacity(sources.len());
    for (index, (source, boundary)) in sources.into_iter().zip(&proof.sources).enumerate() {
        if usize::from(source.index) != index || source.index != boundary.index {
            return Err(invalid(
                "KV cutover requires every source index exactly once",
            ));
        }
        let shard = KvShard {
            layout: options.source_layout.clone(),
            index: source.index,
            count,
        };
        locked.push(lock_source(source, boundary, &shard, &id, options)?);
    }
    if let Some(stage) = stage {
        for source in &locked {
            if !source.retired {
                source.data.put(WITNESS, &source.retirement)?;
            }
        }
        publish_reshard(stage, destination, parent)?;
    } else {
        if locked.iter().any(|source| !source.retired) {
            return Err(invalid(
                "KV cutover receipt exists without all source fences",
            ));
        }
        File::open(parent)?.sync_all()?;
    }
    drop(locked);
    drop(prepared_locks);
    Ok(())
}

struct LockedSource {
    data: Store,
    _sql: Store,
    retired: bool,
    retirement: Vec<u8>,
}

fn lock_source(
    source: ReshardCutoverSource,
    boundary: &CheckpointBoundary,
    shard: &KvShard,
    id: &[u8; 32],
    options: &ReshardOptions,
) -> io::Result<LockedSource> {
    let (data, sql) = open_shard_stores(&source.directory, source.store_key.as_deref(), options)?;
    // Existing server versions strictly decode this witness as KvShard.
    // Recording retirement here prevents them from initializing or leasing
    // the original placement, even when they ignore newer marker files.
    let retirement = serde_json::to_vec(&serde_json::json!({
        "retired_by": hex_digest(id),
        "source_index": shard.index,
    }))?;
    let observed = data
        .get(WITNESS)?
        .ok_or_else(|| invalid("missing KV source witness"))?;
    let retired = observed == retirement;
    if !retired && serde_json::from_slice::<KvShard>(&observed).ok().as_ref() != Some(shard) {
        return Err(invalid(
            "KV cutover source is retired by another transition or has a different layout",
        ));
    }
    let [(data_log, data_len), (sql_log, sql_len)] = Store::capture_replication_pair(&data, &sql)?;
    let retirement_bytes =
        (record::HEADER_SIZE + WITNESS.len() + retirement.len() + record::CHECKSUM_SIZE) as u64;
    let retired_length = boundary
        .data_log_bytes
        .checked_add(retirement_bytes)
        .filter(|length| *length <= options.max_log_bytes_per_shard)
        .ok_or_else(|| invalid("KV source log has insufficient room for its retirement witness"))?;
    let expected_data_len = if retired {
        retired_length
    } else {
        boundary.data_log_bytes
    };
    if data_len != expected_data_len || sql_len != boundary.sql_log_bytes {
        return Err(invalid(
            "KV cutover checkpoint does not cover the final acknowledged source",
        ));
    }
    let manifest = sign_checkpoint_members(
        [(data_log, boundary.data_log_bytes), (sql_log, sql_len)],
        &source.archive_key,
        options.max_log_bytes_per_shard.saturating_mul(2),
    )?;
    if format!("{:x}", Sha256::digest(manifest)) != boundary.manifest_sha256 {
        return Err(invalid(
            "KV cutover source history differs from the sealed checkpoint",
        ));
    }
    if retired {
        let mut seen = false;
        data_log.visit_synchronized_range(boundary.data_log_bytes, data_len, |key, value| {
            if seen || key.as_ref() != WITNESS || value.is_none() {
                return Err(invalid("KV cutover source has writes after retirement"));
            }
            seen = true;
            Ok(())
        })?;
        if !seen {
            return Err(invalid("KV cutover source retirement is missing"));
        }
    }
    Ok(LockedSource {
        data,
        _sql: sql,
        retired,
        retirement,
    })
}

fn cutover_id(proof: &Proof, resolved: &Path, key: &[u8; 32]) -> io::Result<[u8; 32]> {
    let mut mac = Hmac::<Sha256>::new_from_slice(key).expect("fixed-length key");
    mac.update(b"EMDA KV cutover receipt v1\0");
    mac.update(&proof_mac(proof, key)?.finalize().into_bytes());
    mac.update(resolved.as_os_str().as_encoded_bytes());
    Ok(mac.finalize().into_bytes().into())
}

fn write_receipt(directory: &Path, id: &[u8; 32]) -> io::Result<()> {
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(directory.join(RECEIPT))?;
    file.write_all(id)?;
    file.sync_all()
}

fn verify_receipt(destination: &Path, id: &[u8; 32]) -> io::Result<()> {
    let mut file = directory::open_regular_readonly(
        &destination.join(RECEIPT),
        "KV cutover receipt must be a regular file",
    )?;
    let mut observed = [0; 32];
    let mut extra = [0];
    file.read_exact(&mut observed)?;
    if &observed != id || file.read(&mut extra)? != 0 {
        return Err(invalid(
            "KV cutover destination belongs to another transition",
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kv_shard::{ReshardCheckpoint, bind, prepare_checkpoints};

    #[test]
    fn cutover_resumes_after_only_one_retirement_is_durable() {
        let temp = tempfile::tempdir().unwrap();
        let root = std::fs::canonicalize(temp.path()).unwrap();
        let options = ReshardOptions {
            source_layout: "before".into(),
            destination_layout: "after".into(),
            destination_shards: 3,
            max_log_bytes_per_shard: 65_536,
            max_live_keys_per_shard: 128,
            max_live_key_bytes_per_shard: 8 << 20,
        };
        let key = [8; 32];
        let archive_key = [9; 32];
        let source = |index| ReshardCutoverSource {
            index,
            directory: root.join(format!("old-{index}")),
            store_key: None,
            archive_key: Zeroizing::new(archive_key),
        };
        let binding = |index| KvShard {
            layout: options.source_layout.clone(),
            index,
            count: 2,
        };
        let mut checkpoints = Vec::new();
        for index in 0..2 {
            let dir = source(index).directory;
            let checkpoint = root.join(format!("checkpoint-{index}"));
            std::fs::create_dir_all(dir.join("data")).unwrap();
            std::fs::create_dir_all(dir.join("sql")).unwrap();
            std::fs::create_dir(&checkpoint).unwrap();
            let mut data = options.open_store(&dir.join("data"), None).unwrap();
            let mut sql = options.open_store(&dir.join("sql"), None).unwrap();
            bind(&mut data, &mut sql, Some(&binding(index))).unwrap();
            let manifest =
                crate::capture_encrypted_project_checkpoint(&data, &sql, &archive_key, 65_536)
                    .unwrap();
            std::fs::write(checkpoint.join("manifest"), manifest).unwrap();
            for (name, store) in [("data.emda", data), ("sql.emda", sql)] {
                store
                    .backup_encrypted_detailed(
                        checkpoint.join(name),
                        &archive_key,
                        Default::default(),
                    )
                    .unwrap();
            }
            checkpoints.push(ReshardCheckpoint {
                directory: checkpoint,
                archive_key: Zeroizing::new(archive_key),
            });
        }
        let prepared = root.join("prepared");
        let destination = root.join("serving");
        prepare_checkpoints(checkpoints, &prepared, &options, &key, 262_144).unwrap();
        let proof = read_plan_proof(&prepared, &options, 2, &key).unwrap();
        let id = cutover_id(&proof, &destination, &key).unwrap();
        let first = lock_source(source(0), &proof.sources[0], &binding(0), &id, &options).unwrap();
        first.data.put(WITNESS, &first.retirement).unwrap();
        drop(first);
        assert!(!destination.exists());

        let other = root.join("other");
        assert!(
            cutover_checkpoints(
                &prepared,
                vec![source(0), source(1)],
                &other,
                &options,
                &key
            )
            .is_err()
        );
        assert!(!other.exists());
        cutover_checkpoints(
            &prepared,
            vec![source(0), source(1)],
            &destination,
            &options,
            &key,
        )
        .unwrap();
        assert!(destination.join(RECEIPT).is_file());
        for index in 0..2 {
            let locked = lock_source(
                source(index),
                &proof.sources[usize::from(index)],
                &binding(index),
                &id,
                &options,
            )
            .unwrap();
            assert!(locked.retired);
        }
    }
}
