//! Fixed KV layout binding and offline preparation of a replacement layout.

use crate::{BatchOperation, Store, StoreRecoveryLimits, backup, staging::Stage};
use serde::{Deserialize, Serialize};
use std::fs::{DirBuilder, File};
use std::io;
use std::os::unix::fs::DirBuilderExt;
use std::path::{Path, PathBuf};

const WITNESS: &[u8] = b"\0emda.kv-shard.v1";
const PAGE_ENTRIES: usize = 64;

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

/// Resource and placement limits for offline KV redistribution.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ReshardOptions {
    pub source_layout: String,
    pub destination_layout: String,
    pub destination_shards: u16,
    pub max_log_bytes_per_shard: u64,
    pub max_live_keys_per_shard: usize,
}

impl ReshardOptions {
    pub fn validate(&self) -> io::Result<()> {
        if !valid_layout(&self.source_layout)
            || !valid_layout(&self.destination_layout)
            || self.source_layout == self.destination_layout
            || !(2..=256).contains(&self.destination_shards)
            || self.max_log_bytes_per_shard < 4096
            || !(2..=1_000_000).contains(&self.max_live_keys_per_shard)
        {
            return Err(invalid("invalid KV reshard options"));
        }
        Ok(())
    }

    fn open_store(&self, path: &Path, key: Option<&[u8; 32]>) -> io::Result<Store> {
        const KEY_BYTES: usize = 8 * 1024 * 1024;
        if let Some(key) = key {
            Store::open_encrypted_with_limits(
                path,
                key,
                StoreRecoveryLimits {
                    max_log_bytes: Some(self.max_log_bytes_per_shard),
                    max_live_keys: Some(self.max_live_keys_per_shard),
                    max_live_key_bytes: Some(KEY_BYTES),
                    ..Default::default()
                },
            )
        } else {
            Store::open_with_resource_limits(
                path,
                Some(self.max_log_bytes_per_shard),
                Some(self.max_live_keys_per_shard),
                Some(KEY_BYTES),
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
}

fn ordered_sources(
    stores: Vec<ReshardSource>,
    options: &ReshardOptions,
    encrypt_destination: bool,
) -> io::Result<Vec<Source>> {
    let count = stores.len();
    if !(2..=256).contains(&count) {
        return Err(invalid("KV reshard requires a complete source layout"));
    }
    let mut sources = Vec::with_capacity(count);
    for input in stores {
        if input.key.is_some() && !encrypt_destination {
            return Err(invalid(
                "encrypted KV sources require an encrypted destination",
            ));
        }
        let data_path = input.directory.join("data");
        let sql_path = input.directory.join("sql");
        for path in [&data_path, &sql_path] {
            if !std::fs::symlink_metadata(path.join("records.log"))?.is_file() {
                return Err(invalid("KV reshard source log must be a regular file"));
            }
        }
        let store = options.open_store(&data_path, input.key.as_deref())?;
        let sql = options.open_store(&sql_path, input.key.as_deref())?;
        let shard = KvShard::read(&store)?
            .filter(|shard| {
                shard.valid()
                    && shard.layout == options.source_layout
                    && usize::from(shard.count) == count
            })
            .ok_or_else(|| invalid("KV reshard source layout does not match"))?;
        if !sql.scan(None, None, 1)?.is_empty() {
            return Err(invalid("KV shard SQL store must be empty"));
        }
        sources.push(Source {
            shard,
            store,
            _sql: sql,
        });
    }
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
    // Retain the SQL store locks until publication too.
    Ok(sources)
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
        let BatchOperation::Put { key, value } = *operation else {
            unreachable!("reshard only copies live values");
        };
        store.put(key, value)?;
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
    options.validate()?;
    let parent = backup::available_parent_directory(destination)?;
    let resolved_parent = std::fs::canonicalize(parent)?;
    for source in &stores {
        if resolved_parent.starts_with(std::fs::canonicalize(&source.directory)?) {
            return Err(invalid("KV reshard destination is inside a source project"));
        }
    }
    let sources = ordered_sources(stores, options, destination_key.is_some())?;
    let mut stage = Stage::directory(parent)?;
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
        data.close_private_store()?;
        sql.close_private_store()?;
        for directory in [&path.join("data"), &path.join("sql"), &path] {
            File::open(directory)?.sync_all()?;
        }
    }
    if expected != verified {
        return Err(invalid("KV reshard destination is missing keys"));
    }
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
    Ok(verified)
}
