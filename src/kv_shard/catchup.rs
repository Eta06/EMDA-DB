//! Replay authenticated KV changes into a new, private layout generation.

use super::{
    CheckpointBoundary, Destination, KvShard, PAGE_ENTRIES, ReshardOptions, invalid, kv_key,
    make_targets, open_shard_stores, publish_reshard, scan, sync_target, validate_preparation,
    write_group,
};
use crate::backup::encrypted::project::visit_project_checkpoint_suffix;
use crate::{BatchOperation, FullLogRestoreLimits, Store, capture_encrypted_project_checkpoint};
use hmac::{Hmac, Mac};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fs::{File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use zeroize::Zeroizing;

mod cutover;
pub use cutover::{
    DistributedActivation, RemoteSource, ReshardCutoverSource, RetirementReceipt,
    cutover_checkpoints, retire_remote_source,
};

const PROOF_FILE: &str = "reshard-checkpoints.json";
const FENCE_MARKER: &str = "reshard-cutover-pending";
const MAX_PROOF_BYTES: u64 = 128 * 1024;

/// A source shard's previously used checkpoint and its next retained point.
pub struct ReshardAdvance {
    pub index: u16,
    pub base_directory: PathBuf,
    pub head_directory: PathBuf,
    pub archive_key: Zeroizing<[u8; 32]>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Proof {
    version: u8,
    source_layout: String,
    destination_layout: String,
    destination_shards: u16,
    sources: Vec<CheckpointBoundary>,
    target_sha256: Vec<String>,
}

#[derive(Deserialize, Serialize)]
struct SealedProof {
    #[serde(flatten)]
    proof: Proof,
    mac: [u8; 32],
}

pub(super) fn hex_digest(digest: &[u8; 32]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut hex = String::with_capacity(digest.len() * 2);
    for &byte in digest {
        hex.push(char::from(DIGITS[usize::from(byte >> 4)]));
        hex.push(char::from(DIGITS[usize::from(byte & 0xf)]));
    }
    hex
}

pub(super) fn shard_proof(
    data: &Store,
    sql: &Store,
    key: &[u8; 32],
    log_cap: u64,
) -> io::Result<String> {
    let manifest = capture_encrypted_project_checkpoint(data, sql, key, log_cap.saturating_mul(2))?;
    Ok(format!("{:x}", Sha256::digest(manifest)))
}

fn proof_mac(proof: &Proof, key: &[u8; 32]) -> io::Result<Hmac<Sha256>> {
    let mut mac = Hmac::<Sha256>::new_from_slice(key).expect("fixed-length key");
    mac.update(b"EMDA KV reshard proof v2\0");
    mac.update(&serde_json::to_vec(proof)?);
    Ok(mac)
}

pub(super) fn write_proof(
    directory: &Path,
    options: &ReshardOptions,
    sources: Vec<CheckpointBoundary>,
    target_sha256: Vec<String>,
    key: &[u8; 32],
) -> io::Result<()> {
    let proof = Proof {
        version: 2,
        source_layout: options.source_layout.clone(),
        destination_layout: options.destination_layout.clone(),
        destination_shards: options.destination_shards,
        sources,
        target_sha256,
    };
    let mac = proof_mac(&proof, key)?.finalize().into_bytes().into();
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(directory.join(PROOF_FILE))?;
    serde_json::to_writer(&mut file, &SealedProof { proof, mac })?;
    file.write_all(b"\n")?;
    file.sync_all()?;
    for index in 0..options.destination_shards {
        let shard = directory.join(format!("shard-{index:03}"));
        OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(shard.join(FENCE_MARKER))?
            .sync_all()?;
        File::open(shard)?.sync_all()?;
    }
    Ok(())
}

/// Reject serving a checkpoint-based generation before a fenced cutover.
pub fn require_servable(directory: &Path) -> io::Result<()> {
    for name in [FENCE_MARKER, PROOF_FILE] {
        match directory.join(name).symlink_metadata() {
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(error) => return Err(error),
            Ok(_) => return Err(invalid("KV reshard generation is pending fenced cutover")),
        }
    }
    Ok(())
}

fn read_proof(directory: &Path, key: &[u8; 32]) -> io::Result<Proof> {
    let mut bytes = Vec::new();
    crate::directory::open_regular_readonly(
        &directory.join(PROOF_FILE),
        "KV reshard proof must be a regular file",
    )?
    .take(MAX_PROOF_BYTES + 1)
    .read_to_end(&mut bytes)?;
    if bytes.len() as u64 > MAX_PROOF_BYTES {
        return Err(invalid("KV reshard proof exceeds size limit"));
    }
    let sealed: SealedProof = serde_json::from_slice(&bytes)?;
    proof_mac(&sealed.proof, key)?
        .verify_slice(&sealed.mac)
        .map_err(|_| invalid("KV reshard proof authentication failed"))?;
    Ok(sealed.proof)
}

fn read_plan_proof(
    directory: &Path,
    options: &ReshardOptions,
    source_count: usize,
    key: &[u8; 32],
) -> io::Result<Proof> {
    let proof = read_proof(directory, key)?;
    if proof.version != 2
        || proof.source_layout != options.source_layout
        || proof.destination_layout != options.destination_layout
        || proof.destination_shards != options.destination_shards
        || proof.sources.len() != source_count
        || proof.target_sha256.len() != usize::from(options.destination_shards)
    {
        return Err(invalid("KV reshard base proof does not match the plan"));
    }
    Ok(proof)
}

fn copy_sealed_targets(
    base: &Path,
    proof: &Proof,
    targets: &[Destination],
    options: &ReshardOptions,
    key: &[u8; 32],
) -> io::Result<Vec<(Store, Store)>> {
    let mut base_locks = Vec::with_capacity(targets.len());
    for (target, digest) in targets.iter().zip(&proof.target_sha256) {
        let index = target.shard.index;
        let path = base.join(format!("shard-{index:03}"));
        let (data, sql) = open_verified_target(&path, &target.shard, digest, options, key)?;
        scan(&data, |page| {
            let mut operations = Vec::with_capacity(page.len());
            for (raw, value) in page {
                let Some(name) = kv_key(raw)? else { continue };
                if !target.shard.contains(name) {
                    return Err(invalid("KV reshard base contains an invalid placement"));
                }
                operations.push(BatchOperation::Put { key: raw, value });
            }
            write_group(&target.store, &operations)
        })?;
        base_locks.push((data, sql));
    }
    Ok(base_locks)
}

fn open_verified_target(
    path: &Path,
    shard: &KvShard,
    digest: &str,
    options: &ReshardOptions,
    key: &[u8; 32],
) -> io::Result<(Store, Store)> {
    let (data, sql) = open_shard_stores(path, Some(key), options)?;
    if KvShard::read(&data)?.as_ref() != Some(shard)
        || shard_proof(&data, &sql, key, options.max_log_bytes_per_shard)? != digest
    {
        return Err(invalid("KV reshard base shard changed since it was sealed"));
    }
    Ok((data, sql))
}

fn seal_targets(
    targets: Vec<Destination>,
    options: &ReshardOptions,
    key: &[u8; 32],
) -> io::Result<Vec<String>> {
    let mut digests = Vec::with_capacity(targets.len());
    for Destination { shard, path, store } in targets {
        store.close_private_store()?;
        let (data, sql) = open_shard_stores(&path, Some(key), options)?;
        if KvShard::read(&data)?.as_ref() != Some(&shard) {
            return Err(invalid(
                "KV reshard destination has an invalid placement witness",
            ));
        }
        digests.push(shard_proof(
            &data,
            &sql,
            key,
            options.max_log_bytes_per_shard,
        )?);
        sync_target(&path, data, sql)?;
    }
    Ok(digests)
}

/// Builds a new generation from a sealed base and a complete set of
/// authenticated advances. The existing generation is held under store
/// locks and left available for a retry. Cutover requires fencing separately.
pub fn advance_checkpoints(
    base: &Path,
    mut advances: Vec<ReshardAdvance>,
    destination: &Path,
    options: &ReshardOptions,
    key: &[u8; 32],
    max_scan_bytes_per_store: u64,
) -> io::Result<u64> {
    let parent = validate_preparation(
        advances.len(),
        std::iter::once(base).chain(advances.iter().flat_map(|source| {
            [
                source.base_directory.as_path(),
                source.head_directory.as_path(),
            ]
        })),
        destination,
        options,
    )?;
    let proof = read_plan_proof(base, options, advances.len(), key)?;
    let old_count = advances.len() as u16;
    advances.sort_unstable_by_key(|advance| advance.index);
    for (index, (advance, boundary)) in advances.iter().zip(&proof.sources).enumerate() {
        if usize::from(advance.index) != index || advance.index != boundary.index {
            return Err(invalid(
                "KV reshard catch-up requires every source index exactly once",
            ));
        }
    }

    let stage = crate::staging::Stage::directory(parent)?;
    let targets = make_targets(&stage, options, Some(key))?;
    let base_locks = copy_sealed_targets(base, &proof, &targets, options, key)?;

    let limits = FullLogRestoreLimits {
        max_log_bytes: Some(options.max_log_bytes_per_shard),
        max_log_scan_bytes: Some(max_scan_bytes_per_store),
    };
    let mut count = 0_u64;
    let mut boundaries = Vec::with_capacity(advances.len());
    for (advance, old) in advances.into_iter().zip(proof.sources) {
        let mut page = ChangePage::default();
        let suffix = visit_project_checkpoint_suffix(
            &advance.base_directory,
            &advance.head_directory,
            &advance.archive_key,
            limits,
            |log, raw, location| {
                let name = kv_key(raw)?
                    .ok_or_else(|| invalid("KV reshard suffix changes the placement witness"))?;
                if crate::remote::kv_shard_index(name, old_count) != Some(advance.index) {
                    return Err(invalid("KV reshard suffix key belongs to another shard"));
                }
                let index = crate::remote::kv_shard_index(name, options.destination_shards)
                    .expect("valid key and layout");
                let bytes = raw.len() + location.map_or(0, |value| value.length());
                if page.changes.len() == PAGE_ENTRIES
                    || page.bytes + bytes > crate::record::MAX_VALUE
                {
                    page.flush(&targets)?;
                }
                let value = location.map(|location| log.read(location)).transpose()?;
                page.changes.push((index, raw.to_vec(), value));
                page.bytes += bytes;
                count = count
                    .checked_add(1)
                    .ok_or_else(|| invalid("KV reshard change count overflow"))?;
                Ok(())
            },
        )?;
        if old.data_log_bytes != suffix.base_offsets[0]
            || old.sql_log_bytes != suffix.base_offsets[1]
            || old.manifest_sha256 != hex_digest(&suffix.base_digest)
        {
            return Err(invalid(
                "KV reshard suffix does not start at the sealed source boundary",
            ));
        }
        page.flush(&targets)?;
        boundaries.push(CheckpointBoundary {
            index: advance.index,
            data_log_bytes: suffix.head_offsets[0],
            sql_log_bytes: suffix.head_offsets[1],
            manifest_sha256: hex_digest(&suffix.head_digest),
        });
    }

    let digests = seal_targets(targets, options, key)?;
    write_proof(stage.path(), options, boundaries, digests, key)?;
    publish_reshard(stage, destination, parent)?;
    drop(base_locks);
    Ok(count)
}

#[derive(Default)]
struct ChangePage {
    bytes: usize,
    changes: Vec<(u16, Vec<u8>, Option<Vec<u8>>)>,
}

impl ChangePage {
    fn flush(&mut self, targets: &[Destination]) -> io::Result<()> {
        if self.changes.is_empty() {
            return Ok(());
        }
        let mut groups = vec![Vec::new(); targets.len()];
        for (index, raw, value) in &self.changes {
            groups[usize::from(*index)].push(match value {
                Some(value) => BatchOperation::Put { key: raw, value },
                None => BatchOperation::Delete { key: raw },
            });
        }
        for (target, operations) in targets.iter().zip(groups) {
            write_group(&target.store, &operations)?;
        }
        self.changes.clear();
        self.bytes = 0;
        Ok(())
    }
}
