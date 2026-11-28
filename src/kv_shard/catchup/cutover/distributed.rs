//! An activation intent ties independently retired shards to one publication.

use super::super::open_verified_target;
use super::*;
use crate::backup::encrypted::project::authenticated_offsets;
use crate::kv_shard::FreezeReceipt;
use serde::{Deserialize, Serialize};
use std::os::unix::fs::MetadataExt;

const INTENT: &str = "reshard-activation.intent";

/// A source's durable retirement for a specific destination intent.
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RetirementReceipt {
    pub freeze: FreezeReceipt,
    pub activation: [u8; 32],
    pub mac: [u8; 32],
}

fn retirement_mac(freeze: &FreezeReceipt, activation: &[u8; 32], key: &[u8; 32]) -> Hmac<Sha256> {
    let mut mac = Hmac::<Sha256>::new_from_slice(key).expect("fixed-length key");
    mac.update(b"EMDA KV distributed retirement v1\0");
    mac.update(&freeze.mac);
    mac.update(activation);
    mac
}

fn source_boundary(freeze: &FreezeReceipt, key: &[u8; 32]) -> io::Result<CheckpointBoundary> {
    let checkpoint: &[u8; 120] = freeze
        .checkpoint
        .as_slice()
        .try_into()
        .map_err(|_| invalid("KV freeze receipt has an invalid checkpoint length"))?;
    freeze.verify(checkpoint, key)?;
    let [data_log_bytes, sql_log_bytes] = authenticated_offsets(checkpoint, key)?;
    Ok(CheckpointBoundary {
        index: freeze.body.shard.index,
        data_log_bytes,
        sql_log_bytes,
        manifest_sha256: hex_digest(&freeze.body.checkpoint_sha256),
    })
}

/// Retires one stopped, authoritative source after checking its frozen boundary.
/// The source must be the sole writable copy under the storage authority.
pub fn retire_remote_source(
    source: ReshardCutoverSource,
    project: &str,
    freeze: FreezeReceipt,
    activation: [u8; 32],
    options: &ReshardOptions,
) -> io::Result<RetirementReceipt> {
    options.validate()?;
    let shard = &freeze.body.shard;
    if !shard.valid()
        || shard.index != source.index
        || shard.layout != options.source_layout
        || freeze.body.project != project
        || freeze.body.transition == [0; 32]
        || activation == [0; 32]
    {
        return Err(invalid("KV retirement does not match the frozen source"));
    }
    let boundary = source_boundary(&freeze, &source.archive_key)?;
    let mac = retirement_mac(&freeze, &activation, &source.archive_key)
        .finalize()
        .into_bytes()
        .into();
    let locked = lock_source(source, &boundary, shard, &activation, options)?;
    if !locked.retired {
        locked.data.put(WITNESS, &locked.retirement)?;
    }
    Ok(RetirementReceipt {
        freeze,
        activation,
        mac,
    })
}

/// One expected source identity with an attestation and its archive key.
pub struct RemoteSource<T> {
    pub project: String,
    pub index: u16,
    pub archive_key: Zeroizing<[u8; 32]>,
    pub receipt: T,
}

/// One destination-owned activation. Keep its intent on the destination host.
pub struct DistributedActivation<'a> {
    pub prepared: &'a Path,
    pub destination: &'a Path,
    pub transition: [u8; 32],
    pub options: &'a ReshardOptions,
    pub key: &'a [u8; 32],
}

impl DistributedActivation<'_> {
    /// Persist a single activation identity before retiring any source.
    pub fn begin(&self, mut sources: Vec<RemoteSource<FreezeReceipt>>) -> io::Result<[u8; 32]> {
        let (proof, _, path) = self.validate(sources.len())?;
        sources.sort_unstable_by_key(|source| source.index);
        let mut identities = Sha256::new();
        for (index, (source, boundary)) in sources.iter().zip(&proof.sources).enumerate() {
            self.verify_source(source, &source.receipt, boundary, index, sources.len())?;
            identities.update(source.receipt.mac);
        }
        let identities = identities.finalize().into();
        for (index, digest) in (0..self.options.destination_shards).zip(&proof.target_sha256) {
            open_verified_target(
                &self.prepared.join(format!("shard-{index:03}")),
                &KvShard {
                    layout: self.options.destination_layout.clone(),
                    index,
                    count: self.options.destination_shards,
                },
                digest,
                self.options,
                self.key,
            )?;
        }
        let intent = self.prepared.join(INTENT);
        let id = match self.load_intent(&intent, &proof, &path, &identities) {
            Err(error) if error.kind() == io::ErrorKind::NotFound => {
                let mut nonce = [0; 32];
                aws_lc_rs::rand::fill(&mut nonce)
                    .map_err(|_| io::Error::other("could not create an activation identity"))?;
                let id = self.activation_id(&proof, &path, &nonce, &identities)?;
                let mut file = tempfile::NamedTempFile::new_in(self.prepared)?;
                file.write_all(&nonce)?;
                file.write_all(&id)?;
                file.as_file().sync_all()?;
                match file.persist_noclobber(&intent) {
                    Ok(_) => {}
                    Err(error) if error.error.kind() == io::ErrorKind::AlreadyExists => {}
                    Err(error) => return Err(error.error),
                }
                self.load_intent(&intent, &proof, &path, &identities)
            }
            result => result,
        }?;
        match self.destination.symlink_metadata() {
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Ok(info) if info.is_dir() => verify_receipt(self.destination, &id)?,
            Ok(_) => return Err(invalid("KV activation destination already exists")),
            Err(error) => return Err(error),
        }
        Ok(id)
    }

    /// Atomically publish only after all sources are retired for this intent.
    pub fn publish(&self, mut sources: Vec<RemoteSource<RetirementReceipt>>) -> io::Result<()> {
        let (proof, parent, path) = self.validate(sources.len())?;
        sources.sort_unstable_by_key(|source| source.index);
        let mut identities = Sha256::new();
        for (index, (source, boundary)) in sources.iter().zip(&proof.sources).enumerate() {
            self.verify_source(
                source,
                &source.receipt.freeze,
                boundary,
                index,
                sources.len(),
            )?;
            identities.update(source.receipt.freeze.mac);
        }
        let id = self.load_intent(
            &self.prepared.join(INTENT),
            &proof,
            &path,
            &identities.finalize().into(),
        )?;
        for source in &sources {
            let receipt = &source.receipt;
            if receipt.activation != id {
                return Err(invalid(
                    "KV retirement receipt belongs to a different activation",
                ));
            }
            retirement_mac(&receipt.freeze, &id, &source.archive_key)
                .verify_slice(&receipt.mac)
                .map_err(|_| invalid("KV retirement receipt authentication failed"))?;
        }

        match self.destination.symlink_metadata() {
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Ok(info) if info.is_dir() => {
                verify_receipt(self.destination, &id)?;
                return File::open(parent)?.sync_all();
            }
            Ok(_) => return Err(invalid("KV activation destination already exists")),
            Err(error) => return Err(error),
        }
        let stage = Stage::directory(parent)?;
        let targets = make_targets(&stage, self.options, Some(self.key))?;
        let _locks = copy_sealed_targets(self.prepared, &proof, &targets, self.options, self.key)?;
        seal_targets(targets, self.options, self.key)?;
        write_receipt(stage.path(), &id)?;
        publish_reshard(stage, self.destination, parent)
    }

    fn verify_source<T>(
        &self,
        source: &RemoteSource<T>,
        freeze: &FreezeReceipt,
        boundary: &CheckpointBoundary,
        index: usize,
        count: usize,
    ) -> io::Result<()> {
        let body = &freeze.body;
        if index != usize::from(source.index)
            || body.shard.index != source.index
            || usize::from(body.shard.count) != count
            || body.shard.layout != self.options.source_layout
            || body.project != source.project
            || body.transition != self.transition
            || source_boundary(freeze, &source.archive_key)? != *boundary
        {
            return Err(invalid(
                "KV freeze receipt does not match the sealed layout",
            ));
        }
        Ok(())
    }

    fn validate(&self, source_count: usize) -> io::Result<(Proof, &Path, PathBuf)> {
        self.options.validate()?;
        if self.transition == [0; 32] || !(2..=256).contains(&source_count) {
            return Err(invalid(
                "KV activation requires a transition and complete source layout",
            ));
        }
        let parent = backup::parent_directory(self.destination)?;
        let path = std::fs::canonicalize(parent)?.join(
            self.destination
                .file_name()
                .expect("validated destination name"),
        );
        let prepared = std::fs::canonicalize(self.prepared)?;
        if path.starts_with(&prepared) || prepared.starts_with(&path) {
            return Err(invalid(
                "KV activation destination overlaps prepared layout",
            ));
        }
        let proof = read_plan_proof(self.prepared, self.options, source_count, self.key)?;
        Ok((proof, parent, path))
    }

    fn activation_id(
        &self,
        proof: &Proof,
        path: &Path,
        nonce: &[u8; 32],
        identities: &[u8; 32],
    ) -> io::Result<[u8; 32]> {
        let mut mac = Hmac::<Sha256>::new_from_slice(self.key).expect("fixed-length key");
        mac.update(b"EMDA KV distributed activation v1\0");
        mac.update(nonce);
        mac.update(&self.transition);
        mac.update(identities);
        mac.update(&proof_mac(proof, self.key)?.finalize().into_bytes());
        mac.update(path.as_os_str().as_encoded_bytes());
        Ok(mac.finalize().into_bytes().into())
    }

    fn load_intent(
        &self,
        intent: &Path,
        proof: &Proof,
        path: &Path,
        identities: &[u8; 32],
    ) -> io::Result<[u8; 32]> {
        use rustix::fs::{Mode, OFlags, open};
        let fd = open(
            intent,
            OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
            Mode::empty(),
        )?;
        let mut file = File::from(fd);
        let info = file.metadata()?;
        if !info.is_file()
            || info.len() != 64
            || info.nlink() != 1
            || info.uid() != rustix::process::geteuid().as_raw()
            || info.mode() & 0o077 != 0
        {
            return Err(invalid("invalid private KV activation intent"));
        }
        let mut nonce = [0; 32];
        let mut id = [0; 32];
        file.read_exact(&mut nonce)?;
        file.read_exact(&mut id)?;
        if self.activation_id(proof, path, &nonce, identities)? != id {
            return Err(invalid(
                "KV activation intent belongs to a different destination or transition",
            ));
        }
        file.sync_all()?;
        File::open(self.prepared)?.sync_all()?;
        Ok(id)
    }
}
