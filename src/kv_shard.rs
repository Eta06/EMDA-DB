//! Fixed KV layout binding and verified preparation of a replacement layout.

use crate::{
    BatchOperation, FullLogRestoreLimits, Store, StoreRecoveryLimits, backup, staging::Stage,
};
use serde::{Deserialize, Serialize};
use std::ffi::OsStr;
use std::fs::{DirBuilder, File};
use std::io;
use std::os::unix::fs::DirBuilderExt;
use std::path::{Path, PathBuf};

const WITNESS: &[u8] = b"\0emda.kv-shard.v1";
const PAGE_ENTRIES: usize = 64;

mod catchup;
mod freeze_proof;
pub use catchup::{
    DistributedActivation, RemoteSource, ReshardAdvance, ReshardCutoverSource, RetirementReceipt,
    advance_checkpoints, cutover_checkpoints, require_servable, retire_remote_source,
};
pub use freeze_proof::{FreezeReceipt, FreezeReceiptBody};

/// The immutable placement of one shard.
#[derive(Clone, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct KvShard {
    pub layout: String,
    pub index: u16,
    pub count: u16,
}

impl KvShard {
    pub fn valid(&self) -> bool {
        valid_layout(&self.layout) && (2..=256).contains(&self.count) && self.index < self.count
    }

    pub fn contains(&self, key: &str) -> bool {
        crate::remote::kv_shard_index(key, self.count) == Some(self.index)
    }

    fn read(store: &Store) -> io::Result<Option<Self>> {
        store
            .get(WITNESS)?
            .map(|raw| serde_json::from_slice::<Self>(&raw).map_err(io::Error::from))
            .transpose()
    }
}

fn valid_layout(layout: &str) -> bool {
    (1..=48).contains(&layout.len())
        && layout
            .bytes()
            .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'-')
}

fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, message)
}

/// Binds an empty project to a shard or checks an existing binding.
pub fn bind(data: &mut Store, sql: &mut Store, expected: Option<&KvShard>) -> io::Result<()> {
    match (KvShard::read(data)?, expected) {
        (None, None) => Ok(()),
        (Some(found), Some(expected)) if &found == expected && found.valid() => Ok(()),
        (Some(_), Some(_)) => Err(invalid("KV shard layout differs from the persisted layout")),
        (Some(_), None) => Err(invalid("KV shard configuration is required for this store")),
        (None, Some(expected)) => {
            if !expected.valid() {
                return Err(invalid("invalid KV shard layout"));
            }
            if !data.scan(None, None, 1)?.is_empty() || !sql.scan(None, None, 1)?.is_empty() {
                return Err(invalid("initial KV shard requires empty project stores"));
            }
            data.put(WITNESS, &serde_json::to_vec(expected)?)
        }
    }
}

/// Resource and placement limits for KV redistribution.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ReshardOptions {
    pub source_layout: String,
    pub destination_layout: String,
    pub destination_shards: u16,
    pub max_log_bytes_per_shard: u64,
    pub max_live_keys_per_shard: usize,
    /// Live encoded key bytes per store, including historical replay peaks.
    #[serde(default = "default_shard_key_bytes")]
    pub max_live_key_bytes_per_shard: usize,
}

fn default_shard_key_bytes() -> usize {
    8 << 20
}

impl ReshardOptions {
    pub fn validate(&self) -> io::Result<()> {
        if !valid_layout(&self.source_layout)
            || !valid_layout(&self.destination_layout)
            || self.source_layout == self.destination_layout
            || !(2..=256).contains(&self.destination_shards)
            || self.max_log_bytes_per_shard < 4096
            || !(1..=(64 << 20)).contains(&self.max_live_key_bytes_per_shard)
            || !(2..=1_000_000).contains(&self.max_live_keys_per_shard)
        {
            return Err(invalid("invalid KV reshard options"));
        }
        Ok(())
    }

    fn open_store(&self, path: &Path, key: Option<&[u8; 32]>) -> io::Result<Store> {
        self.validate()?;
        if let Some(key) = key {
            Store::open_encrypted_with_limits(
                path,
                key,
                StoreRecoveryLimits {
                    max_log_bytes: Some(self.max_log_bytes_per_shard),
                    max_live_keys: Some(self.max_live_keys_per_shard),
                    max_live_key_bytes: Some(self.max_live_key_bytes_per_shard),
                    ..Default::default()
                },
            )
        } else {
            Store::open_with_resource_limits(
                path,
                Some(self.max_log_bytes_per_shard),
                Some(self.max_live_keys_per_shard),
                Some(self.max_live_key_bytes_per_shard),
            )
        }
    }
}

/// One quiesced shard project and its optional native store key.
pub struct ReshardSource {
    pub directory: PathBuf,
    pub key: Option<zeroize::Zeroizing<[u8; 32]>>,
}

struct Source {
    shard: KvShard,
    store: Store,
    _sql: Store,
    checkpoint: Option<CheckpointBoundary>,
}

fn open_shard_stores(
    directory: &Path,
    key: Option<&[u8; 32]>,
    options: &ReshardOptions,
) -> io::Result<(Store, Store)> {
    let data_path = directory.join("data");
    let sql_path = directory.join("sql");
    for path in [&data_path, &sql_path] {
        if !std::fs::symlink_metadata(path.join("records.log"))?.is_file() {
            return Err(invalid("KV reshard source log must be a regular file"));
        }
    }
    let store = options.open_store(&data_path, key)?;
    let sql = options.open_store(&sql_path, key)?;
    if !sql.scan(None, None, 1)?.is_empty() {
        return Err(invalid("KV shard SQL store must be empty"));
    }
    Ok((store, sql))
}

fn open_source(
    directory: &Path,
    key: Option<&[u8; 32]>,
    count: usize,
    options: &ReshardOptions,
) -> io::Result<Source> {
    let (store, sql) = open_shard_stores(directory, key, options)?;
    let shard = KvShard::read(&store)?
        .filter(|shard| {
            shard.valid()
                && shard.layout == options.source_layout
                && usize::from(shard.count) == count
        })
        .ok_or_else(|| invalid("KV reshard source layout does not match"))?;
    Ok(Source {
        shard,
        store,
        _sql: sql,
        checkpoint: None,
    })
}

fn order_sources(sources: &mut [Source]) -> io::Result<()> {
    sources.sort_unstable_by_key(|source| source.shard.index);
    if sources
        .iter()
        .enumerate()
        .any(|(index, source)| usize::from(source.shard.index) != index)
    {
        return Err(invalid(
            "KV reshard requires every source index exactly once",
        ));
    }
    Ok(())
}

/// A retained project checkpoint containing its manifest and both archives.
pub struct ReshardCheckpoint {
    pub directory: PathBuf,
    pub archive_key: zeroize::Zeroizing<[u8; 32]>,
}

#[derive(Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct CheckpointBoundary {
    index: u16,
    data_log_bytes: u64,
    sql_log_bytes: u64,
    manifest_sha256: String,
}

fn kv_key(raw: &[u8]) -> io::Result<Option<&str>> {
    if raw == WITNESS {
        return Ok(None);
    }
    let key = raw
        .strip_prefix(b"K")
        .and_then(|key| std::str::from_utf8(key).ok())
        .filter(|key| (1..=1023).contains(&key.len()))
        .ok_or_else(|| invalid("KV shard contains an invalid key"))?;
    Ok(Some(key))
}

fn scan(
    store: &Store,
    mut visit: impl FnMut(&[(Vec<u8>, Vec<u8>)]) -> io::Result<()>,
) -> io::Result<()> {
    let mut after = None;
    loop {
        let page = store.scan(after.as_deref(), None, PAGE_ENTRIES)?;
        if page.is_empty() {
            return Ok(());
        }
        visit(&page)?;
        after = page.into_iter().last().map(|(key, _)| key);
    }
}

struct Destination {
    shard: KvShard,
    path: PathBuf,
    store: Store,
}

fn write_group(store: &Store, operations: &[BatchOperation<'_>]) -> io::Result<()> {
    if operations.is_empty() {
        return Ok(());
    }
    if crate::record::batch::BatchLayout::new(operations).is_ok() {
        return store.write_batch(operations);
    }
    for operation in operations {
        match *operation {
            BatchOperation::Put { key, value } => store.put(key, value)?,
            BatchOperation::Delete { key } => store.delete(key)?,
        }
    }
    Ok(())
}

/// Prepares an independently dispatchable layout without changing source ownership.
/// The caller must keep the old routes quiesced through cutover.
pub fn prepare(
    stores: Vec<ReshardSource>,
    destination: &Path,
    options: &ReshardOptions,
    destination_key: Option<&[u8; 32]>,
) -> io::Result<u64> {
    let parent = validate_preparation(
        stores.len(),
        stores.iter().map(|source| source.directory.as_path()),
        destination,
        options,
    )?;
    let count = stores.len();
    let mut sources = Vec::with_capacity(count);
    for input in stores {
        if input.key.is_some() && destination_key.is_none() {
            return Err(invalid(
                "encrypted KV sources require an encrypted destination",
            ));
        }
        sources.push(open_source(
            &input.directory,
            input.key.as_deref(),
            count,
            options,
        )?);
    }
    prepare_verified(sources, destination, parent, options, destination_key)
}

/// Prepares a replacement layout at independently captured source boundaries.
/// The result requires catch-up and a fenced cutover before it can serve writes.
pub fn prepare_checkpoints(
    checkpoints: Vec<ReshardCheckpoint>,
    destination: &Path,
    options: &ReshardOptions,
    destination_key: &[u8; 32],
    max_scan_bytes_per_store: u64,
) -> io::Result<u64> {
    let count = checkpoints.len();
    let parent = validate_preparation(
        count,
        checkpoints.iter().map(|source| source.directory.as_path()),
        destination,
        options,
    )?;
    let restored = Stage::directory(parent)?;
    let limits = FullLogRestoreLimits {
        max_log_bytes: Some(options.max_log_bytes_per_shard),
        max_log_scan_bytes: Some(max_scan_bytes_per_store),
    };
    let mut sources = Vec::with_capacity(count);
    for (index, checkpoint) in checkpoints.into_iter().enumerate() {
        let (path, [data_log_bytes, sql_log_bytes], digest) =
            backup::encrypted::project::restore_staged_checkpoint(
                &checkpoint.directory,
                &restored,
                OsStr::new(&format!("source-{index:03}")),
                &checkpoint.archive_key,
                destination_key,
                limits,
            )?;
        let mut source = open_source(&path, Some(destination_key), count, options)?;
        source.checkpoint = Some(CheckpointBoundary {
            index: source.shard.index,
            data_log_bytes,
            sql_log_bytes,
            manifest_sha256: catchup::hex_digest(&digest),
        });
        sources.push(source);
    }
    prepare_verified(sources, destination, parent, options, Some(destination_key))
}

fn validate_preparation<'a, 'b>(
    count: usize,
    directories: impl Iterator<Item = &'b Path>,
    destination: &'a Path,
    options: &ReshardOptions,
) -> io::Result<&'a Path> {
    options.validate()?;
    if !(2..=256).contains(&count) {
        return Err(invalid("KV reshard requires a complete source layout"));
    }
    let parent = backup::available_parent_directory(destination)?;
    let resolved_parent = std::fs::canonicalize(parent)?;
    for directory in directories {
        if resolved_parent.starts_with(std::fs::canonicalize(directory)?) {
            return Err(invalid("KV reshard destination is inside a source"));
        }
    }
    Ok(parent)
}

fn make_targets(
    stage: &Stage,
    options: &ReshardOptions,
    destination_key: Option<&[u8; 32]>,
) -> io::Result<Vec<Destination>> {
    let count = options.destination_shards;
    let mut targets = Vec::with_capacity(usize::from(count));
    for index in 0..count {
        let path = stage.path().join(format!("shard-{index:03}"));
        for directory in [&path, &path.join("data"), &path.join("sql")] {
            DirBuilder::new().mode(0o700).create(directory)?;
        }
        let mut store = options.open_store(&path.join("data"), destination_key)?;
        let mut sql = options.open_store(&path.join("sql"), destination_key)?;
        let shard = KvShard {
            layout: options.destination_layout.clone(),
            index,
            count,
        };
        bind(&mut store, &mut sql, Some(&shard))?;
        sql.close_private_store()?;
        targets.push(Destination { shard, path, store });
    }
    Ok(targets)
}

fn prepare_verified(
    mut sources: Vec<Source>,
    destination: &Path,
    parent: &Path,
    options: &ReshardOptions,
    destination_key: Option<&[u8; 32]>,
) -> io::Result<u64> {
    order_sources(&mut sources)?;
    let stage = Stage::directory(parent)?;
    let count = options.destination_shards;
    let targets = make_targets(&stage, options, destination_key)?;
    let mut expected = 0;
    for source in &sources {
        scan(&source.store, |page| {
            let mut groups = vec![Vec::new(); targets.len()];
            for (raw, value) in page {
                let Some(key) = kv_key(raw)? else { continue };
                if !source.shard.contains(key) {
                    return Err(invalid("KV reshard source key belongs to another shard"));
                }
                let index =
                    crate::remote::kv_shard_index(key, count).expect("valid key and layout");
                groups[usize::from(index)].push(BatchOperation::Put { key: raw, value });
                expected += 1;
            }
            for (target, operations) in targets.iter().zip(&groups) {
                write_group(&target.store, operations)?;
            }
            Ok(())
        })?;
    }

    let boundaries: Vec<_> = sources
        .iter_mut()
        .filter_map(|source| source.checkpoint.take())
        .collect();
    let mut target_proofs = Vec::new();
    let mut verified = 0;
    for Destination { shard, path, store } in targets {
        store.close_private_store()?;
        let mut data = options.open_store(&path.join("data"), destination_key)?;
        let mut sql = options.open_store(&path.join("sql"), destination_key)?;
        bind(&mut data, &mut sql, Some(&shard))?;
        scan(&data, |page| {
            for (raw, value) in page {
                let Some(key) = kv_key(raw)? else { continue };
                let old_count = sources.len() as u16;
                let old =
                    crate::remote::kv_shard_index(key, old_count).expect("valid key and layout");
                if !shard.contains(key)
                    || sources[usize::from(old)].store.get(raw)?.as_deref()
                        != Some(value.as_slice())
                {
                    return Err(invalid("KV reshard destination differs from source"));
                }
                verified += 1;
            }
            Ok(())
        })?;
        if !boundaries.is_empty() {
            target_proofs.push(catchup::shard_proof(
                &data,
                &sql,
                destination_key.expect("checkpoint destinations use a native key"),
                options.max_log_bytes_per_shard,
            )?);
        }
        sync_target(&path, data, sql)?;
    }
    if expected != verified {
        return Err(invalid("KV reshard destination is missing keys"));
    }
    if !boundaries.is_empty() {
        catchup::write_proof(
            stage.path(),
            options,
            boundaries,
            target_proofs,
            destination_key.expect("checkpoint destinations use a native key"),
        )?;
    }
    publish_reshard(stage, destination, parent)?;
    Ok(verified)
}

fn sync_target(path: &Path, data: Store, sql: Store) -> io::Result<()> {
    data.close_private_store()?;
    sql.close_private_store()?;
    for directory in [&path.join("data"), &path.join("sql"), path] {
        File::open(directory)?.sync_all()?;
    }
    Ok(())
}

fn publish_reshard(mut stage: Stage, destination: &Path, parent: &Path) -> io::Result<()> {
    File::open(stage.path())?.sync_all()?;
    stage.publish(destination)?;
    File::open(parent)
        .and_then(|directory| directory.sync_all())
        .map_err(|error| {
            io::Error::new(
                error.kind(),
                format!("reshard destination may exist but directory sync failed: {error}"),
            )
        })?;
    stage.publication_synchronized();
    Ok(())
}

#[cfg(test)]
mod limit_tests {
    use super::*;

    fn plan_small_encrypted(path: &Path, key: &[u8; 32], legacy: &ReshardOptions) {
        let mut small = ReshardOptions {
            source_layout: "old".into(),
            destination_layout: "new".into(),
            destination_shards: 2,
            max_log_bytes_per_shard: 65536,
            max_live_keys_per_shard: 100,
            max_live_key_bytes_per_shard: 2,
        };
        let store = small.open_store(path, Some(key)).unwrap();
        store.put(b"Ka", b"a").unwrap();
        assert!(store.put(b"Kb", b"b").is_err());
        drop(store);
        small.max_live_key_bytes_per_shard = 1;
        assert!(small.open_store(path, Some(key)).is_err());
        let reopened = legacy.open_store(path, Some(key)).unwrap();
        assert!(reopened.get(b"Kb").unwrap().is_none());
        assert_eq!(
            reopened.get(b"Ka").unwrap().as_deref(),
            Some(b"a".as_slice())
        );
    }

    #[test]
    fn reshard_key_budget_covers_historical_peaks() {
        let mut plan = serde_json::json!({
            "source_layout": "old", "destination_layout": "new",
            "destination_shards": 2, "max_log_bytes_per_shard": 33554432,
            "max_live_keys_per_shard": 10000
        });
        let legacy: ReshardOptions = serde_json::from_value(plan.clone()).unwrap();
        assert_eq!(legacy.max_live_key_bytes_per_shard, 8 << 20);
        for bytes in [0, (64 << 20) + 1] {
            plan["max_live_key_bytes_per_shard"] = bytes.into();
            assert!(
                serde_json::from_value::<ReshardOptions>(plan.clone())
                    .unwrap()
                    .validate()
                    .is_err()
            );
        }
        plan["max_live_key_bytes_per_shard"] = (16 << 20).into();
        let raised: ReshardOptions = serde_json::from_value(plan).unwrap();
        let dir = tempfile::tempdir().unwrap();
        let encrypted = dir.path().join("encrypted");
        let key = [17; 32];
        plan_small_encrypted(&encrypted, &key, &legacy);
        let path = dir.path().join("store");
        let store = raised.open_store(&path, None).unwrap();
        for page in 0..16_u32 {
            let keys: Vec<_> = (0..512)
                .map(|slot| {
                    let mut raw = vec![0; 1024];
                    raw[..4].copy_from_slice(&(page * 512 + slot).to_be_bytes());
                    raw
                })
                .collect();
            let ops: Vec<_> = keys
                .iter()
                .map(|key| BatchOperation::Put { key, value: b"" })
                .collect();
            store.write_batch(&ops).unwrap();
        }
        store.put(b"K", b"kept").unwrap();
        store.delete(&[0; 1024]).unwrap();
        drop(store);
        assert!(legacy.open_store(&path, None).is_err());
        let store = raised.open_store(&path, None).unwrap();
        assert_eq!(
            store.get(b"K").unwrap().as_deref(),
            Some(b"kept".as_slice())
        );
        assert!(store.get(&[0; 1024]).unwrap().is_none());
    }
}
