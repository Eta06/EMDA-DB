//! Experimental delta-run publication and delta-aware opening.
//!
//! Only a store opened with [`CheckpointStore::open_managed_with_deltas`]
//! publishes or reads delta runs. Every other open path refuses a manifest
//! that lists them.
//!
//! Verification differs from a full rollover in one documented way. A delta
//! publication replays and hashes only its own log range, continuing a
//! prefix hash held in memory, so it does not reread older log bytes. A
//! physical change to the already covered prefix after this handle verified
//! it is therefore not detected when the delta is published; the next open
//! hashes the whole log prefix again and refuses the store. A full rollover
//! rereads the prefix and detects it at publication time.
use super::delta::{self, Changes, DeltaRun};
use super::selection::{self, DeltaChain, DeltaRef};
use super::{CheckpointStore, State, StateWrite};
use crate::log::Log;
use crate::record;
use sha2::{Digest, Sha256};
use std::io;
use std::sync::Arc;

/// Most delta runs this prototype keeps before a merge is required.
pub(crate) const MAX_PROTOTYPE_RUNS: usize = 4;
/// Independent chain budget for all verified runs held in memory, checked
/// from the manifest before any run is read.
pub(crate) const DELTA_CHAIN_MAX_KEYS: u64 = 65_536;
/// Encoded bytes of all runs in the chain, checked before any run is read.
pub(crate) const DELTA_CHAIN_MAX_BYTES: u64 = 8 * 1024 * 1024;

/// A running SHA-256 of the log prefix `[0, boundary]` for one log file.
pub(super) struct PrefixHash {
    pub(super) log_id: Option<crate::witness::LogId>,
    pub(super) boundary: u64,
    pub(super) hasher: Sha256,
}

fn unsupported(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::Unsupported, message)
}

/// Checks a manifest's chain against the independent budget and the base,
/// before any run file is opened.
pub(super) fn admit_chain(
    chain: &DeltaChain,
    base_boundary: u64,
    per_run_bytes: u64,
) -> io::Result<()> {
    let mut keys = 0_u64;
    let mut bytes = 0_u64;
    for (index, run) in chain.runs.iter().enumerate() {
        let parent = if index == 0 {
            base_boundary
        } else {
            chain.runs[index - 1].boundary
        };
        if run.parent != parent {
            return Err(record::invalid_data(
                "delta runs do not continue from the verified base",
            ));
        }
        if run.file_bytes > per_run_bytes {
            return Err(record::invalid_data("delta run exceeds its size limit"));
        }
        keys = keys.saturating_add(run.entries);
        bytes = bytes.saturating_add(run.file_bytes);
    }
    if chain.runs.len() > MAX_PROTOTYPE_RUNS
        || keys > DELTA_CHAIN_MAX_KEYS
        || bytes > DELTA_CHAIN_MAX_BYTES
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "delta chain exceeds its memory budget",
        ));
    }
    Ok(())
}

/// Replays `(start, end]`, hashing it into `hasher`, and returns the final
/// change for every key. At most `max_keys` distinct keys are accepted.
fn replay_changes(
    log: &Log,
    start: u64,
    end: u64,
    witnessed: u64,
    hasher: &mut Sha256,
    max_keys: usize,
) -> io::Result<Changes> {
    let mut changes = Changes::new();
    log.visit_records_with_digest(start, end, witnessed, hasher, |key, location| {
        if let Some(existing) = changes.get_mut(key.as_ref()) {
            *existing = location;
            return Ok(());
        }
        if changes.len() >= max_keys {
            return Err(record::invalid_data(
                "delta range has more keys than its run",
            ));
        }
        changes.insert(Arc::from(key.as_ref()), location);
        Ok(())
    })?;
    Ok(changes)
}

/// Loads every run of a verified base's chain, requires each to match its
/// manifest, the log identity and the exact replay of its range, and checks
/// each recorded prefix digest. `hasher` covers `[0, base boundary]` on entry
/// and the newest run's boundary on return.
pub(super) fn verify_chain(
    log: &Log,
    chain: &DeltaChain,
    witnessed: u64,
    hasher: &mut Sha256,
    per_run_bytes: u64,
) -> io::Result<Vec<Arc<DeltaRun>>> {
    let log_id = log
        .id()
        .ok_or_else(|| unsupported("delta runs require a log with an identity"))?;
    if chain.log_id != log_id {
        return Err(record::invalid_data("delta chain belongs to another log"));
    }
    let mut runs = Vec::with_capacity(chain.runs.len());
    for reference in &chain.runs {
        if reference.boundary > witnessed {
            return Err(record::invalid_data(
                "delta run extends past the witnessed log",
            ));
        }
        let run = delta::load(
            &reference.path,
            &reference.digest,
            reference.file_bytes,
            reference.entries,
            per_run_bytes,
        )?;
        if run.log_id != log_id
            || run.parent != reference.parent
            || run.boundary != reference.boundary
        {
            return Err(record::invalid_data(
                "delta run does not match its manifest",
            ));
        }
        // The run's own boundary must be a record end in its range.
        let replayed = replay_changes(
            log,
            run.parent,
            run.boundary,
            run.boundary,
            hasher,
            run.changes.len(),
        )?;
        if <[u8; 32]>::from(hasher.clone().finalize()) != run.prefix_digest {
            return Err(record::invalid_data(
                "delta run prefix digest does not match the log",
            ));
        }
        if replayed != *run.changes {
            return Err(record::invalid_data(
                "delta run does not match the replay of its log range",
            ));
        }
        runs.push(Arc::new(run));
    }
    Ok(runs)
}

impl CheckpointStore {
    /// Experimental: opens a managed store and its delta runs, verifying the
    /// whole log prefix once and every run against the replay of its range.
    /// Rollovers on this handle publish delta runs instead of a new base.
    /// A run that fails verification fails the open; it never falls back to
    /// the base alone. An unwitnessed complete tail is not adopted here.
    #[doc(hidden)]
    pub fn open_managed_with_deltas(path: impl AsRef<std::path::Path>) -> io::Result<Self> {
        Self::open_source_using(
            path.as_ref(),
            super::OpenSource::ManagedWithDeltas,
            super::OpenLimits::default(),
            (super::CheckpointRecoveryLimits::default(), None),
            crate::log::Log::open_checkpoint_writer,
            selection::synchronize,
            None,
        )
    }

    /// Experimental: publishes the overlay as a delta run. The caller holds
    /// the writer gate. See the module notes for the verification model.
    pub(super) fn publish_delta_locked(&self, state: &mut StateWrite<'_>) -> io::Result<()> {
        if !self.delta_mode {
            return Err(unsupported("delta runs need open_managed_with_deltas"));
        }
        let result = self.publish_delta_inner(state, || Ok(()));
        if let Err(error) = &result {
            if error.kind() == io::ErrorKind::Other {
                // A failed or uncertain manifest replacement poisons the
                // handle; reopening resolves the visible manifest.
                state.failed = true;
            }
        }
        result
    }

    fn publish_delta_inner(
        &self,
        state: &mut State,
        before_manifest: impl FnOnce() -> io::Result<()>,
    ) -> io::Result<()> {
        let selected = state
            .selection
            .clone()
            .ok_or_else(|| unsupported("delta runs need a managed selection"))?;
        let mut references = selected
            .deltas
            .as_ref()
            .map(|chain| chain.runs.clone())
            .unwrap_or_default();
        if references.len() >= MAX_PROTOTYPE_RUNS {
            return Err(unsupported(
                "delta chain is full; merging is not implemented yet",
            ));
        }
        if state.view.overlay.is_empty() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "no changes to publish as a delta run",
            ));
        }
        let start = state.view.suffix_start();
        let boundary = self.log.len()?;
        if boundary.checked_sub(start) != Some(state.view.tail_bytes) {
            return Err(record::invalid_data("checkpoint suffix length changed"));
        }
        let log_id = self
            .log
            .id()
            .ok_or_else(|| unsupported("delta runs require a log with an identity"))?;
        self.log.verify_witness()?;
        let mut hasher = match state.prefix_hash.take() {
            Some(prefix) if prefix.boundary == start && prefix.log_id == Some(log_id) => {
                prefix.hasher
            }
            _ => crate::checkpoint::hash_log_prefix(&self.log, start)?,
        };
        let replayed = replay_changes(
            &self.log,
            start,
            boundary,
            boundary,
            &mut hasher,
            state.view.overlay.len(),
        )?;
        if replayed != *state.view.overlay {
            return Err(record::invalid_data(
                "checkpoint overlay does not match verified suffix",
            ));
        }
        let run = DeltaRun {
            log_id,
            parent: start,
            boundary,
            prefix_digest: hasher.clone().finalize().into(),
            changes: Arc::clone(&state.view.overlay),
        };
        let bytes = delta::encode(&run)?;
        let digest = delta::file_digest(&bytes);
        // A unique name: a run left by an uncertain earlier attempt at the
        // same boundary is never reused or removed.
        let nonce = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map_or(0, |elapsed| elapsed.as_nanos());
        let path = self
            .path
            .join(format!("delta-{boundary:020}-{nonce:x}.emda-run"));
        let reference = DeltaRef {
            path: path.clone(),
            digest,
            parent: start,
            boundary,
            entries: run.changes.len() as u64,
            file_bytes: bytes.len() as u64,
        };
        references.push(reference);
        let chain = DeltaChain {
            log_id,
            runs: references,
        };
        admit_chain(
            &chain,
            state.view.base.log_boundary(),
            self.delta_run_bytes(),
        )
        .map_err(|error| io::Error::new(io::ErrorKind::InvalidInput, error))?;
        let next = selected
            .with_deltas(Some(chain))
            .map_err(|error| io::Error::new(io::ErrorKind::InvalidInput, error))?;
        // Before the manifest changes, a failure leaves nothing referenced.
        let mut created = false;
        let staged = (|| {
            delta::write_new(&path, &bytes)?;
            created = true;
            crate::directory::sync_existing(&self.path)?;
            let loaded = delta::load(
                &path,
                &digest,
                bytes.len() as u64,
                run.changes.len() as u64,
                self.delta_run_bytes(),
            )?;
            if loaded.changes != run.changes || loaded.prefix_digest != run.prefix_digest {
                return Err(record::invalid_data("staged delta run does not read back"));
            }
            Ok(loaded)
        })();
        let loaded = match staged {
            Ok(loaded) => loaded,
            Err(error) => {
                // Remove only a file this attempt created; never another one.
                if created {
                    let _ = std::fs::remove_file(&path);
                }
                return Err(io::Error::new(io::ErrorKind::InvalidData, error));
            }
        };
        // From the replacement on, an error is uncertain: keep every file.
        selection::publish(
            &self.path,
            &next,
            before_manifest,
            selection::sync_ancestors,
        )
        .map_err(|error| {
            io::Error::other(format!("delta manifest publication is uncertain: {error}"))
        })?;
        state.selection = Some(next);
        Arc::make_mut(&mut state.view.deltas).push(Arc::new(loaded));
        state.view.overlay = Arc::new(Default::default());
        state.view.tail_bytes = 0;
        state.view.tail_operations = 0;
        state.overlay_key_bytes = 0;
        state.prefix_hash = Some(Box::new(PrefixHash {
            log_id: Some(log_id),
            boundary,
            hasher,
        }));
        Ok(())
    }

    /// Experimental: publishes the current overlay as a delta run now.
    #[doc(hidden)]
    pub fn publish_delta(&self) -> io::Result<()> {
        let mut state = self.write()?;
        self.publish_delta_locked(&mut state)
    }

    /// Experimental: the number of published delta runs on this handle.
    #[doc(hidden)]
    pub fn delta_runs(&self) -> io::Result<usize> {
        Ok(self.read()?.view.deltas.len())
    }

    pub(super) fn delta_run_bytes(&self) -> u64 {
        delta::max_file_bytes(self.max_tail_keys, self.max_tail_key_bytes)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{BatchOperation, Store};
    use std::path::{Path, PathBuf};

    fn managed(root: &Path, count: u64) -> PathBuf {
        let path = root.join("store");
        let store = Store::open(&path).unwrap();
        for n in 0..count {
            store.put(format!("k{n:05}").as_bytes(), b"base").unwrap();
        }
        let digest = store.checkpoint_to(root.join("initial")).unwrap();
        drop(store);
        let checkpoint = CheckpointStore::open(&path, root.join("initial"), &digest).unwrap();
        checkpoint.rollover_managed(root.join("managed")).unwrap();
        std::fs::canonicalize(path).unwrap()
    }

    fn reference(path: &str, parent: u64, boundary: u64, entries: u64, bytes: u64) -> DeltaRef {
        DeltaRef {
            path: PathBuf::from(path),
            digest: [0; 32],
            parent,
            boundary,
            entries,
            file_bytes: bytes,
        }
    }

    #[test]
    fn chain_budget_is_checked_from_the_manifest_before_any_run_is_read() {
        let per_run = delta::max_file_bytes(16_384, 4 * 1024 * 1024);
        let half = DELTA_CHAIN_MAX_KEYS / 2;
        // Two runs, each valid alone, whose keys together exceed the budget.
        let chain = DeltaChain {
            log_id: [1; 16],
            runs: vec![
                reference("/missing/a", 100, 200, half, 1_000),
                reference("/missing/b", 200, 300, half + 1, 1_000),
            ],
        };
        // The files do not exist: refusal happens before opening them.
        assert_eq!(
            admit_chain(&chain, 100, per_run).unwrap_err().kind(),
            io::ErrorKind::InvalidInput
        );
        let bytes = DeltaChain {
            log_id: [1; 16],
            runs: vec![
                reference("/missing/a", 100, 200, 1, DELTA_CHAIN_MAX_BYTES / 2),
                reference("/missing/b", 200, 300, 1, DELTA_CHAIN_MAX_BYTES / 2 + 1),
            ],
        };
        assert!(admit_chain(&bytes, 100, per_run).is_err());
        let fits = DeltaChain {
            log_id: [1; 16],
            runs: vec![
                reference("/missing/a", 100, 200, half, 1_000),
                reference("/missing/b", 200, 300, half, 1_000),
            ],
        };
        admit_chain(&fits, 100, per_run).unwrap();
        // The first run must continue from the verified base boundary.
        assert_eq!(
            admit_chain(&fits, 99, per_run).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
    }

    #[test]
    fn a_consistent_forged_run_is_refused_by_the_replay_check() {
        let root = tempfile::tempdir().unwrap();
        let path = managed(root.path(), 50);
        {
            let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
            store.put(b"k00001", b"new").unwrap();
            store.put(b"z-added", b"value").unwrap();
            store.publish_delta().unwrap();
        }
        let selected = selection::load_with_deltas(&path).unwrap().unwrap();
        let chain = selected.deltas.clone().unwrap();
        let original = &chain.runs[0];
        let bytes = std::fs::read(&original.path).unwrap();
        let mut run = delta::decode(&bytes, &original.digest).unwrap();
        // Turn a real write into a tombstone with every digest made consistent.
        Arc::make_mut(&mut run.changes).insert(Arc::from(&b"z-added"[..]), None);
        let forged = delta::encode(&run).unwrap();
        let forged_path = path.join("forged.emda-run");
        std::fs::write(&forged_path, &forged).unwrap();
        let mut runs = chain.runs.clone();
        runs[0] = DeltaRef {
            path: forged_path,
            digest: delta::file_digest(&forged),
            file_bytes: forged.len() as u64,
            ..runs[0].clone()
        };
        let next = selected
            .with_deltas(Some(DeltaChain { runs, ..chain }))
            .unwrap();
        selection::publish(&path, &next, || Ok(()), |_| Ok(())).unwrap();
        let error = CheckpointStore::open_managed_with_deltas(&path)
            .err()
            .unwrap();
        assert!(
            error.to_string().contains("replay of its log range"),
            "{error}"
        );
    }

    #[test]
    fn a_failed_manifest_replacement_fences_the_handle_and_keeps_files() {
        let root = tempfile::tempdir().unwrap();
        let path = managed(root.path(), 50);
        let store = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        store
            .write_batch(&[BatchOperation::Put {
                key: b"k00002",
                value: b"changed",
            }])
            .unwrap();
        let mut state = store.write().unwrap();
        let error = store
            .publish_delta_inner(&mut state, || {
                Err(io::Error::other("injected before rename"))
            })
            .unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::Other);
        // The run was written and is kept: the outcome is treated as uncertain.
        let runs: Vec<_> = std::fs::read_dir(&path)
            .unwrap()
            .filter_map(|entry| {
                let path = entry.unwrap().path();
                path.extension()
                    .is_some_and(|e| e == "emda-run")
                    .then_some(path)
            })
            .collect();
        assert_eq!(runs.len(), 1);
        state.failed = true;
        drop(state);
        assert!(store.get(b"k00002").is_err(), "the handle is fenced");
        drop(store);
        // The previous manifest is still selected; the acknowledged write is
        // recovered from the log.
        assert!(selection::load(&path).unwrap().is_some());
        let reopened = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        assert_eq!(reopened.delta_runs().unwrap(), 0);
        assert_eq!(reopened.get(b"k00002").unwrap().unwrap(), b"changed");
        // A later publication at the same boundary uses a new file.
        reopened.publish_delta().unwrap();
        assert_eq!(reopened.delta_runs().unwrap(), 1);
        drop(reopened);
        let again = CheckpointStore::open_managed_with_deltas(&path).unwrap();
        assert_eq!(again.get(b"k00002").unwrap().unwrap(), b"changed");
    }
}
