//! Explicit offline recovery of a managed checkpoint selection.
use super::rebuild_spill::{SpillLimits, SpillSession};
use super::{CheckpointStore, CheckpointView, selection};
use crate::log::Log;
use sha2::Sha256;
use std::cell::OnceCell;
use std::fs::{self, OpenOptions};
use std::io;
use std::ops::ControlFlow;
use std::path::Path;

#[cfg(all(test, target_os = "linux"))]
thread_local! {
    static BOUNDED_CHILD: std::cell::RefCell<Option<crate::test_support::fork_lock::Child>> = const { std::cell::RefCell::new(None) };
    static CAPTURE_BOUNDED_LOCK: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
}

struct BoundedHooks<'a> {
    before_adopt: &'a mut dyn FnMut() -> io::Result<()>,
    sync_checkpoint_ancestors: &'a mut dyn FnMut(&Path) -> io::Result<()>,
    before_selection_rename: &'a mut dyn FnMut() -> io::Result<()>,
    sync_selection_parent: &'a mut dyn FnMut(&Path) -> io::Result<()>,
}

fn with_standard_hooks<T>(
    body: impl FnOnce(&mut BoundedHooks<'_>) -> io::Result<T>,
) -> io::Result<T> {
    let mut before_adopt = || Ok(());
    let mut sync_checkpoint = |parent: &Path| selection::sync_ancestors(parent);
    let mut before_selection = || Ok(());
    let mut sync_selection = |parent: &Path| selection::sync_ancestors(parent);
    let mut hooks = BoundedHooks {
        before_adopt: &mut before_adopt,
        sync_checkpoint_ancestors: &mut sync_checkpoint,
        before_selection_rename: &mut before_selection,
        sync_selection_parent: &mut sync_selection,
    };
    body(&mut hooks)
}

/// Admission limits for reconstructing a managed checkpoint from a witnessed log.
#[derive(Clone, Copy, Debug)]
pub struct BoundedFullRebuildLimits {
    /// Maximum physical log length, including the header and complete tail.
    pub max_log_bytes: u64,
    /// Maximum log operations, counting every child in a batch.
    pub max_operations: u64,
    /// Maximum simultaneously live keys at any point in the history.
    pub max_live_keys: usize,
    /// Maximum logical bytes of simultaneously live keys at any point.
    pub max_live_key_bytes: u64,
    /// Maximum distinct keys in a replay chunk, from 1 through 65,536.
    pub max_chunk_keys: usize,
    /// Maximum logical key bytes in a replay chunk, from 1 byte through 64 MiB.
    pub max_chunk_key_bytes: usize,
    /// Maximum temporary spill file bytes, including merge inputs and sidecars.
    pub max_spill_bytes: u64,
    /// Maximum simultaneous merge inputs, from 2 through 32.
    pub max_merge_fan_in: usize,
}

/// Admission limits for rebuilding a managed checkpoint from a trusted base.
#[derive(Clone, Copy, Debug)]
pub struct BoundedSuffixRebuildLimits {
    /// Maximum physical log length, including the covered prefix and complete tail.
    pub max_log_bytes: u64,
    /// Maximum suffix operations, counting every child in a batch.
    pub max_operations: u64,
    /// Maximum distinct keys in a replay chunk, from 1 through 65,536.
    pub max_chunk_keys: usize,
    /// Maximum logical key bytes in a replay chunk, from 1 byte through 64 MiB.
    pub max_chunk_key_bytes: usize,
    /// Maximum temporary spill file bytes, including merge inputs and sidecars.
    pub max_spill_bytes: u64,
    /// Maximum simultaneous merge inputs, from 2 through 32.
    pub max_merge_fan_in: usize,
    /// File length and block directory limits for the trusted base.
    pub base_checkpoint: crate::CheckpointViewLimits,
    /// File length and block directory limits for the staged and published output.
    pub output_checkpoint: crate::CheckpointViewLimits,
}

/// Additional independent limits for a trusted-checkpoint rebuild.
#[derive(Clone, Copy, Debug, Default)]
pub struct BoundedSuffixAdmission {
    /// Historical live-key count, including the checkpoint's recorded peak.
    pub max_live_keys: Option<usize>,
    /// Logical live-key bytes at the checkpoint and throughout the suffix.
    /// The checkpoint does not record the peak bytes of earlier history.
    pub max_live_key_bytes: Option<u64>,
    /// Cumulative logical reads from temporary spill files, including rechecks.
    pub max_spill_read_bytes: Option<u64>,
}

/// Optional cumulative read ceilings for bounded managed rebuild.
#[derive(Clone, Copy, Debug, Default)]
pub struct BoundedRebuildReadLimits {
    /// Logical source-log read reservation. Covers three complete passes and
    /// up to seven witnessed identity checks. The reservation includes the
    /// verification after checkpoint publication and assumes a stable source.
    /// Witness files, metadata, and physical retries have separate costs.
    pub max_source_log_read_bytes: Option<u64>,
    /// Logical reads from the trusted checkpoint, when a base is supplied.
    /// Includes both digest passes and uncached block reads.
    pub max_base_checkpoint_read_bytes: Option<u64>,
}

impl CheckpointStore {
    /// Rebuild a missing or obsolete managed checkpoint by spilling a complete
    /// witnessed V2 or V3 log replay. The source log is retained. Limits
    /// apply before tail adoption and include every intermediate batch state.
    /// The checkpoint records the historical key-count peak. It does not
    /// persist the historical key-byte peak in the checkpoint format.
    ///
    /// This requires trusted, stable directories and the exclusive store lock.
    /// It validates the complete history, synchronizes a valid unwitnessed
    /// tail when present, and publishes the checkpoint before selection.
    /// A valid tail can be adopted even when later publication fails.
    /// Spill accounting excludes the checkpoint itself, the staging marker,
    /// filesystem overhead, and total process memory. Sequential merge
    /// inputs use at most two 8 KiB read buffers each.
    pub fn rebuild_managed_selection_full_bounded(
        path: impl AsRef<Path>,
        destination: impl AsRef<Path>,
        limits: BoundedFullRebuildLimits,
    ) -> Result<[u8; 32], crate::ManagedRebuildFailure> {
        Self::rebuild_managed_selection_full_bounded_with_checkpoint_limits(
            path,
            destination,
            limits,
            crate::CheckpointViewLimits::default(),
        )
    }

    /// Rebuild from the complete witnessed log with caller-selected limits
    /// for the checkpoint file and its block directory. The staged output
    /// must fit both limits before the rebuild advances an unwitnessed tail.
    /// The same limits apply to verification after checkpoint publication.
    pub fn rebuild_managed_selection_full_bounded_with_checkpoint_limits(
        path: impl AsRef<Path>,
        destination: impl AsRef<Path>,
        limits: BoundedFullRebuildLimits,
        checkpoint_limits: crate::CheckpointViewLimits,
    ) -> Result<[u8; 32], crate::ManagedRebuildFailure> {
        Self::rebuild_full_with_limits(
            path.as_ref(),
            destination.as_ref(),
            limits,
            checkpoint_limits,
            None,
            BoundedRebuildReadLimits::default(),
            false,
        )
    }

    /// Rebuild from the full log with an inclusive cumulative spill-read cap.
    /// The cap counts logical byte requests to temporary run and offset files,
    /// including read-ahead and repeated integrity reads. It excludes source
    /// and checkpoint reads, filesystem metadata, and physical I/O retries.
    /// Exhaustion returns `NotPublished(InvalidInput)` before tail adoption.
    pub fn rebuild_managed_selection_full_bounded_with_spill_read_limit(
        path: impl AsRef<Path>,
        destination: impl AsRef<Path>,
        limits: BoundedFullRebuildLimits,
        checkpoint_limits: crate::CheckpointViewLimits,
        max_spill_read_bytes: u64,
    ) -> Result<[u8; 32], crate::ManagedRebuildFailure> {
        Self::rebuild_full_with_limits(
            path.as_ref(),
            destination.as_ref(),
            limits,
            checkpoint_limits,
            Some(max_spill_read_bytes),
            BoundedRebuildReadLimits::default(),
            false,
        )
    }

    /// Rebuild from the full log with independent source-log and spill-read
    /// ceilings. It reserves the source bytes under the exclusive lock before
    /// replay, tail adoption, or publication. A full-log rebuild has no trusted
    /// checkpoint reads. The published output has its own file and block caps.
    pub fn rebuild_managed_selection_full_bounded_with_read_limits(
        path: impl AsRef<Path>,
        destination: impl AsRef<Path>,
        limits: BoundedFullRebuildLimits,
        checkpoint_limits: crate::CheckpointViewLimits,
        max_spill_read_bytes: Option<u64>,
        read_limits: BoundedRebuildReadLimits,
    ) -> Result<[u8; 32], crate::ManagedRebuildFailure> {
        Self::rebuild_full_with_limits(
            path.as_ref(),
            destination.as_ref(),
            limits,
            checkpoint_limits,
            max_spill_read_bytes,
            read_limits,
            false,
        )
    }

    /// Initialize a fresh selection on a restored plain log. Unlike a
    /// repair, this must never adopt a tail or replace an existing selection.
    #[doc(hidden)]
    pub fn rebuild_restored_economy_data(
        path: &Path,
        limits: BoundedFullRebuildLimits,
    ) -> Result<[u8; 32], crate::ManagedRebuildFailure> {
        Self::rebuild_full_with_limits(
            path,
            &path.join("base.emda-cp"),
            limits,
            crate::CheckpointViewLimits::default(),
            None,
            BoundedRebuildReadLimits::default(),
            true,
        )
    }

    fn rebuild_full_with_limits(
        path: &Path,
        destination: &Path,
        limits: BoundedFullRebuildLimits,
        checkpoint_limits: crate::CheckpointViewLimits,
        max_spill_read_bytes: Option<u64>,
        read_limits: BoundedRebuildReadLimits,
        clean_restore_only: bool,
    ) -> Result<[u8; 32], crate::ManagedRebuildFailure> {
        crate::publication_outcome::track_managed_rebuild(|tracker| {
            checkpoint_limits.validate()?;
            let mut spill = SpillLimits::new(
                limits.max_chunk_keys,
                limits.max_chunk_key_bytes,
                limits.max_spill_bytes,
                limits.max_merge_fan_in,
                limits.max_operations,
            )?;
            spill.clean_restore_only = clean_restore_only;
            spill.max_spill_read_bytes = max_spill_read_bytes;
            spill.max_log_bytes = Some(limits.max_log_bytes);
            spill.max_source_log_read_bytes = read_limits.max_source_log_read_bytes;
            spill.max_live_keys = Some(limits.max_live_keys);
            spill.max_live_key_bytes = Some(limits.max_live_key_bytes);
            spill.checkpoint_limits = Some(checkpoint_limits);
            with_standard_hooks(|hooks| {
                Self::rebuild_spilling(path, destination, None, spill, Some(tracker), hooks)
            })
        })
    }
    /// Rebuilds managed selection from full-log recovery while exclusively
    /// holding the existing store lock. This is useful when the old checkpoint
    /// is missing or its suffix exceeds managed limits. It loads the ordinary
    /// in-memory index and is not memory- or time-bounded. The store and
    /// selection directory must be trusted; malformed selection metadata is
    /// rejected. The new checkpoint path must not already exist.
    ///
    /// A selection-publication error has an uncertain outcome: reopen the
    /// visible selection, or use full-log recovery if none is visible. This
    /// method returns after releasing the store lock; callers must coordinate
    /// other writers before reopening. It does not reclaim log space.
    pub fn rebuild_managed_selection(
        path: impl AsRef<Path>,
        destination: impl AsRef<Path>,
    ) -> io::Result<[u8; 32]> {
        Self::rebuild_managed_with_hooks(
            path.as_ref(),
            destination.as_ref(),
            || Ok(()),
            selection::sync_ancestors,
        )
    }

    /// Rebuilds managed selection with separate conservative classifications
    /// for checkpoint and selection publication. This releases the store lock
    /// before returning, including on errors; coordinate other writers before
    /// inspecting or reopening either path. Full-log recovery may synchronize
    /// an unacknowledged tail even if no publication begins. No failure returns
    /// a new digest or certifies source health or cleanup.
    pub fn rebuild_managed_selection_detailed(
        path: impl AsRef<Path>,
        destination: impl AsRef<Path>,
    ) -> Result<[u8; 32], crate::ManagedRebuildFailure> {
        crate::publication_outcome::track_managed_rebuild(|tracker| {
            Self::rebuild_managed_using(
                path.as_ref(),
                destination.as_ref(),
                |path, check| {
                    crate::Store::open_with_recovery_checks_tracked(
                        path,
                        crate::StoreRecoveryLimits::default(),
                        None,
                        check,
                        Some(&tracker.tail_adoption),
                    )
                },
                selection::sync_ancestors,
                || Ok(()),
                selection::sync_ancestors,
                Some(tracker),
            )
        })
    }

    /// Rebuilds using optional full-log and live-key limits during recovery.
    /// The log limit counts the whole file. Key count and key-byte limits
    /// apply to every replayed historical state, not just the current state.
    /// These are logical limits, not total process-memory limits, and they
    /// are not persisted for subsequent opens.
    pub fn rebuild_managed_selection_with_limits(
        path: impl AsRef<Path>,
        destination: impl AsRef<Path>,
        max_log_bytes: Option<u64>,
        max_live_keys: Option<usize>,
        max_live_key_bytes: Option<usize>,
    ) -> io::Result<[u8; 32]> {
        Self::rebuild_managed_using(
            path.as_ref(),
            destination.as_ref(),
            |path, check| {
                crate::Store::open_with_recovery_checks(
                    path,
                    max_log_bytes,
                    max_live_keys,
                    max_live_key_bytes,
                    check,
                )
            },
            selection::sync_ancestors,
            || Ok(()),
            selection::sync_ancestors,
            None,
        )
    }

    /// Rebuilds with full-log and historical live-key limits, and returns
    /// structured publication outcomes. The limits have the same semantics
    /// as `rebuild_managed_selection_with_limits` and are not persisted.
    pub fn rebuild_managed_selection_with_limits_detailed(
        path: impl AsRef<Path>,
        destination: impl AsRef<Path>,
        max_log_bytes: Option<u64>,
        max_live_keys: Option<usize>,
        max_live_key_bytes: Option<usize>,
    ) -> Result<[u8; 32], crate::ManagedRebuildFailure> {
        crate::publication_outcome::track_managed_rebuild(|tracker| {
            Self::rebuild_managed_using(
                path.as_ref(),
                destination.as_ref(),
                |path, check| {
                    crate::Store::open_with_recovery_checks_tracked(
                        path,
                        crate::StoreRecoveryLimits {
                            max_log_bytes,
                            max_live_keys,
                            max_live_key_bytes,
                            ..Default::default()
                        },
                        None,
                        check,
                        Some(&tracker.tail_adoption),
                    )
                },
                selection::sync_ancestors,
                || Ok(()),
                selection::sync_ancestors,
                Some(tracker),
            )
        })
    }

    pub(super) fn rebuild_managed_with_hooks(
        path: &Path,
        destination: &Path,
        before_selection_rename: impl FnOnce() -> io::Result<()>,
        sync_selection_parent: impl FnOnce(&Path) -> io::Result<()>,
    ) -> io::Result<[u8; 32]> {
        Self::rebuild_managed_with_sync_hooks(
            path,
            destination,
            selection::sync_ancestors,
            before_selection_rename,
            sync_selection_parent,
        )
    }

    pub(super) fn rebuild_managed_with_sync_hooks(
        path: &Path,
        destination: &Path,
        sync_checkpoint_ancestors: impl FnOnce(&Path) -> io::Result<()>,
        before_selection_rename: impl FnOnce() -> io::Result<()>,
        sync_selection_parent: impl FnOnce(&Path) -> io::Result<()>,
    ) -> io::Result<[u8; 32]> {
        Self::rebuild_managed_using(
            path,
            destination,
            |path, check| crate::Store::open_with_recovery_checks(path, None, None, None, check),
            sync_checkpoint_ancestors,
            before_selection_rename,
            sync_selection_parent,
            None,
        )
    }

    pub(super) fn rebuild_managed_using(
        path: &Path,
        destination: &Path,
        open_store: impl FnOnce(&Path, &dyn Fn() -> io::Result<()>) -> io::Result<crate::Store>,
        sync_checkpoint_ancestors: impl FnOnce(&Path) -> io::Result<()>,
        before_selection_rename: impl FnOnce() -> io::Result<()>,
        sync_selection_parent: impl FnOnce(&Path) -> io::Result<()>,
        tracker: Option<&crate::publication_outcome::ManagedTracker>,
    ) -> io::Result<[u8; 32]> {
        let path = fs::canonicalize(path)?;
        // This is recovery, never creation or initialization of a new store.
        for name in ["store.lock", "records.log"] {
            if !fs::metadata(path.join(name))?.is_file() {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "existing store file is not regular",
                ));
            }
        }
        let parent = crate::backup::parent_directory(destination)?;
        let destination = fs::canonicalize(parent)?.join(
            destination
                .file_name()
                .expect("parent_directory validates the name"),
        );
        if destination == selection::path(&path)
            || destination == super::automatic::root(&path)
            || destination.starts_with(super::automatic::root(&path))
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "checkpoint destination uses the reserved managed checkpoint namespace",
            ));
        }
        selection::Selection::new(destination.clone(), [0; 32])?;
        let initial_selection = OnceCell::new();
        let store = open_store(&path, &|| {
            if let Some(expected) = initial_selection.get() {
                selection::require_unchanged(&path, expected)?;
            } else {
                // The first check runs after acquiring the exclusive store lock.
                initial_selection
                    .set(selection::load(&path)?)
                    .expect("first check captures the initial selection");
            }
            crate::checkpoint::require_available_destination(&destination)
        })?;
        let expected = initial_selection
            .get()
            .expect("managed rebuild open checks the initial selection");
        selection::require_unchanged(&path, expected)?;
        let log_length = fs::metadata(path.join("records.log"))?.len();
        let digest = if let Some(tracker) = tracker {
            match store.checkpoint_to_detailed_with_sync(&destination, sync_checkpoint_ancestors) {
                Ok(digest) => {
                    tracker.checkpoint.begin_publication();
                    digest
                }
                Err(crate::PublicationFailure::NotPublished(error)) => return Err(error),
                Err(crate::PublicationFailure::OutcomeUnknown(error)) => {
                    tracker.checkpoint.begin_publication();
                    return Err(error);
                }
            }
        } else {
            store.checkpoint_to_with_sync(&destination, sync_checkpoint_ancestors)?
        };
        verify_before_selection(&path, &destination, &digest, Default::default(), log_length)?;
        let next = selection::Selection::new(destination, digest)?;
        selection::require_unchanged(&path, expected)?;
        publish_selection(
            &path,
            &next,
            before_selection_rename,
            sync_selection_parent,
            tracker,
        )?;
        Ok(digest)
    }

    /// Rebuilds a managed selection from a trusted base checkpoint and the
    /// witnessed suffix without loading that suffix into an unbounded index.
    ///
    /// The base file must be a regular, non-symlink checkpoint whose digest
    /// matches `trusted_digest`. The covered log prefix is verified before
    /// replay and extends into a digest of the exact suffix bytes replayed,
    /// including records that no longer contribute live values. The staged
    /// checkpoint is checked against this digest before tail adoption and
    /// checkpoint publication.
    /// A missing, unreadable, or digest-mismatched base fails before
    /// publication. This does not fall back to an in-memory full-log rebuild.
    ///
    /// Suffix records are applied in log order. Every DB02 child is applied
    /// before the next child, even when those children share one outer record.
    /// The historical peak is the base checkpoint's key-count peak extended by
    /// every intermediate live-key count. EMDAIDX1 does not store a key-byte
    /// peak, and this method does not invent one.
    ///
    /// `max_chunk_keys` and `max_chunk_key_bytes` bound the distinct suffix
    /// keys retained before a spill flush (1..=65,536 keys and 1..=64 MiB of
    /// logical key bytes). `max_spill_bytes` bounds spill files while merge
    /// inputs and the offset sidecar still exist, not only the finished runs;
    /// the fixed staging marker and filesystem allocation overhead are excluded.
    /// `max_merge_fan_in` is the maximum number of run inputs opened for one
    /// merge (2..=32); the output and its offset file use two further
    /// descriptors. Replay can retain closed runs at multiple merge levels,
    /// and all retained runs count toward the spill byte limit.
    /// `max_operations` bounds the number of suffix operations, counting
    /// every child in a batch. An over-limit batch's enclosing checksum is
    /// still verified, but its children are not decoded, allocated or applied.
    /// Exceeding any limit fails before publication.
    ///
    /// A complete unacknowledged tail is validated, including that the old
    /// witness boundary falls on a record boundary, before the writer advances
    /// the witness after the staged checkpoint has passed verification. A
    /// failure while advancing the witness is not a checkpoint publication, but the
    /// witness may still need inspection. The exclusive store lock is held
    /// until selection publication and its directory synchronization return.
    /// Checkpoint and selection outcomes use the same classification as
    /// `rebuild_managed_selection_detailed` when the detailed method is used.
    ///
    /// Spill bytes live in a private staging directory under the store and are
    /// cleaned up on return on a best-effort basis. A crash or cleanup error can leave a marked stage for
    /// `cleanup_abandoned_staging`. These limits are not a total process-memory
    /// or elapsed-time bound: validating one DB02 record can retain its
    /// existing maximum of 1,024 child keys, and the base view retains its
    /// bounded block directory. Existing rebuild methods are unchanged.
    #[allow(clippy::too_many_arguments)]
    pub fn rebuild_managed_selection_bounded(
        path: impl AsRef<Path>,
        destination: impl AsRef<Path>,
        base_checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
        max_chunk_keys: usize,
        max_chunk_key_bytes: usize,
        max_spill_bytes: u64,
        max_merge_fan_in: usize,
        max_operations: u64,
    ) -> io::Result<[u8; 32]> {
        with_standard_hooks(|hooks| {
            Self::rebuild_bounded_using(
                path.as_ref(),
                destination.as_ref(),
                base_checkpoint.as_ref(),
                trusted_digest,
                SpillLimits::new(
                    max_chunk_keys,
                    max_chunk_key_bytes,
                    max_spill_bytes,
                    max_merge_fan_in,
                    max_operations,
                )?,
                None,
                hooks,
            )
        })
    }

    /// Rebuilds from a trusted base with bounded suffix spill and classified
    /// publication failures. The limits and recovery rules are the same as
    /// `rebuild_managed_selection_bounded`. No failure returns a digest.
    #[allow(clippy::too_many_arguments)]
    pub fn rebuild_managed_selection_bounded_detailed(
        path: impl AsRef<Path>,
        destination: impl AsRef<Path>,
        base_checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
        max_chunk_keys: usize,
        max_chunk_key_bytes: usize,
        max_spill_bytes: u64,
        max_merge_fan_in: usize,
        max_operations: u64,
    ) -> Result<[u8; 32], crate::ManagedRebuildFailure> {
        crate::publication_outcome::track_managed_rebuild(|tracker| {
            with_standard_hooks(|hooks| {
                Self::rebuild_bounded_using(
                    path.as_ref(),
                    destination.as_ref(),
                    base_checkpoint.as_ref(),
                    trusted_digest,
                    SpillLimits::new(
                        max_chunk_keys,
                        max_chunk_key_bytes,
                        max_spill_bytes,
                        max_merge_fan_in,
                        max_operations,
                    )?,
                    Some(tracker),
                    hooks,
                )
            })
        })
    }

    /// Like `rebuild_managed_selection_bounded_detailed`, but rejects a whole
    /// log larger than `max_log_bytes` under the exclusive store lock, before
    /// checkpoint validation or tail adoption. This is an admission limit, not
    /// a bound on repeated verification I/O, elapsed time, or total disk usage.
    #[allow(clippy::too_many_arguments)]
    pub fn rebuild_managed_selection_bounded_with_log_limit_detailed(
        path: impl AsRef<Path>,
        destination: impl AsRef<Path>,
        base_checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
        max_chunk_keys: usize,
        max_chunk_key_bytes: usize,
        max_spill_bytes: u64,
        max_merge_fan_in: usize,
        max_operations: u64,
        max_log_bytes: u64,
    ) -> Result<[u8; 32], crate::ManagedRebuildFailure> {
        crate::publication_outcome::track_managed_rebuild(|tracker| {
            with_standard_hooks(|hooks| {
                let mut limits = SpillLimits::new(
                    max_chunk_keys,
                    max_chunk_key_bytes,
                    max_spill_bytes,
                    max_merge_fan_in,
                    max_operations,
                )?;
                limits.max_log_bytes = Some(max_log_bytes);
                Self::rebuild_bounded_using(
                    path.as_ref(),
                    destination.as_ref(),
                    base_checkpoint.as_ref(),
                    trusted_digest,
                    limits,
                    Some(tracker),
                    hooks,
                )
            })
        })
    }

    /// Rebuilds managed selection from a trusted checkpoint and its suffix
    /// with independent base and output checkpoint limits. The whole-log,
    /// suffix replay, spill and checkpoint limits must all pass before tail
    /// adoption. Admitted logs still undergo full covered-prefix and suffix
    /// verification. The limits do not cap total memory, I/O or elapsed time.
    /// A later publication failure can leave a validated tail adopted.
    pub fn rebuild_managed_selection_bounded_with_limits(
        path: impl AsRef<Path>,
        destination: impl AsRef<Path>,
        base_checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
        limits: BoundedSuffixRebuildLimits,
    ) -> Result<[u8; 32], crate::ManagedRebuildFailure> {
        Self::rebuild_managed_selection_bounded_with_admission(
            path,
            destination,
            base_checkpoint,
            trusted_digest,
            limits,
            BoundedSuffixAdmission::default(),
        )
    }

    /// Rebuild from a trusted checkpoint with an additional inclusive
    /// ceiling on historical live keys. The trusted base's recorded peak
    /// and every ordered suffix mutation, including intermediate DB02
    /// children, must fit before the witness or selection can advance.
    /// An over-limit checkpoint header can reject before the base body or
    /// covered log is read. Admitted checkpoints still undergo full verification.
    /// This bounds live key count. The checkpoint format does not record
    /// historical key bytes, and the separate spill limits still apply.
    pub fn rebuild_managed_selection_bounded_with_live_key_limit(
        path: impl AsRef<Path>,
        destination: impl AsRef<Path>,
        base_checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
        limits: BoundedSuffixRebuildLimits,
        max_live_keys: usize,
    ) -> Result<[u8; 32], crate::ManagedRebuildFailure> {
        Self::rebuild_managed_selection_bounded_with_admission(
            path,
            destination,
            base_checkpoint,
            trusted_digest,
            limits,
            BoundedSuffixAdmission {
                max_live_keys: Some(max_live_keys),
                ..Default::default()
            },
        )
    }

    /// Rebuild from a trusted checkpoint and suffix with an inclusive
    /// cumulative cap on logical reads of temporary run and offset files.
    /// The cap includes read-ahead and repeated integrity reads, and excludes
    /// source and checkpoint reads, filesystem metadata, and physical I/O
    /// retries. Exhaustion returns `NotPublished(InvalidInput)` before tail
    /// adoption. An optional historical live-key ceiling also applies.
    pub fn rebuild_managed_selection_bounded_with_spill_read_limit(
        path: impl AsRef<Path>,
        destination: impl AsRef<Path>,
        base_checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
        limits: BoundedSuffixRebuildLimits,
        max_live_keys: Option<usize>,
        max_spill_read_bytes: u64,
    ) -> Result<[u8; 32], crate::ManagedRebuildFailure> {
        Self::rebuild_managed_selection_bounded_with_admission(
            path,
            destination,
            base_checkpoint,
            trusted_digest,
            limits,
            BoundedSuffixAdmission {
                max_live_keys,
                max_spill_read_bytes: Some(max_spill_read_bytes),
                ..Default::default()
            },
        )
    }

    /// Rebuild with combined live-set and spill-read admission. The byte cap
    /// covers the trusted checkpoint's live keys and every ordered suffix
    /// state, including DB02 children. Limits are inclusive. Admission failure
    /// occurs before tail adoption or either publication. Admitted inputs
    /// still receive full verification. These are logical limits rather than
    /// total heap or elapsed-time bounds.
    pub fn rebuild_managed_selection_bounded_with_admission(
        path: impl AsRef<Path>,
        destination: impl AsRef<Path>,
        base_checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
        limits: BoundedSuffixRebuildLimits,
        admission: BoundedSuffixAdmission,
    ) -> Result<[u8; 32], crate::ManagedRebuildFailure> {
        Self::rebuild_suffix_with_admission(
            path.as_ref(),
            destination.as_ref(),
            base_checkpoint.as_ref(),
            trusted_digest,
            limits,
            admission,
            BoundedRebuildReadLimits::default(),
        )
    }

    /// Also caps cumulative reads from the trusted base checkpoint. Each
    /// verification reserves the file length up front. Each uncached block
    /// read during replay and emission charges its full byte length. This
    /// excludes log, spill and output checkpoint reads and physical I/O
    /// retries. Exhaustion leaves the witness and selection unchanged.
    pub fn rebuild_managed_selection_bounded_with_checkpoint_read_limit(
        path: impl AsRef<Path>,
        destination: impl AsRef<Path>,
        base_checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
        limits: BoundedSuffixRebuildLimits,
        admission: BoundedSuffixAdmission,
        max_base_checkpoint_read_bytes: u64,
    ) -> Result<[u8; 32], crate::ManagedRebuildFailure> {
        Self::rebuild_suffix_with_admission(
            path.as_ref(),
            destination.as_ref(),
            base_checkpoint.as_ref(),
            trusted_digest,
            limits,
            admission,
            BoundedRebuildReadLimits {
                max_base_checkpoint_read_bytes: Some(max_base_checkpoint_read_bytes),
                ..Default::default()
            },
        )
    }

    /// Rebuild from a trusted checkpoint with independent source-log,
    /// trusted checkpoint, and spill-read limits. The source reservation
    /// includes the covered prefix, suffix replay, and both output rechecks.
    /// Read-limit rejection occurs before tail adoption or publication.
    pub fn rebuild_managed_selection_bounded_with_read_limits(
        path: impl AsRef<Path>,
        destination: impl AsRef<Path>,
        base_checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
        limits: BoundedSuffixRebuildLimits,
        admission: BoundedSuffixAdmission,
        read_limits: BoundedRebuildReadLimits,
    ) -> Result<[u8; 32], crate::ManagedRebuildFailure> {
        Self::rebuild_suffix_with_admission(
            path.as_ref(),
            destination.as_ref(),
            base_checkpoint.as_ref(),
            trusted_digest,
            limits,
            admission,
            read_limits,
        )
    }

    fn rebuild_suffix_with_admission(
        path: &Path,
        destination: &Path,
        base_checkpoint: &Path,
        trusted_digest: &[u8; 32],
        limits: BoundedSuffixRebuildLimits,
        admission: BoundedSuffixAdmission,
        read_limits: BoundedRebuildReadLimits,
    ) -> Result<[u8; 32], crate::ManagedRebuildFailure> {
        crate::publication_outcome::track_managed_rebuild(|tracker| {
            limits.base_checkpoint.validate()?;
            limits.output_checkpoint.validate()?;
            let mut spill = SpillLimits::new(
                limits.max_chunk_keys,
                limits.max_chunk_key_bytes,
                limits.max_spill_bytes,
                limits.max_merge_fan_in,
                limits.max_operations,
            )?;
            spill.max_spill_read_bytes = admission.max_spill_read_bytes;
            spill.max_base_checkpoint_read_bytes = read_limits.max_base_checkpoint_read_bytes;
            spill.max_log_bytes = Some(limits.max_log_bytes);
            spill.max_source_log_read_bytes = read_limits.max_source_log_read_bytes;
            spill.max_live_keys = admission.max_live_keys;
            spill.max_live_key_bytes = admission.max_live_key_bytes;
            spill.base_checkpoint_limits = limits.base_checkpoint;
            spill.checkpoint_limits = Some(limits.output_checkpoint);
            with_standard_hooks(|hooks| {
                Self::rebuild_bounded_using(
                    path,
                    destination,
                    base_checkpoint,
                    trusted_digest,
                    spill,
                    Some(tracker),
                    hooks,
                )
            })
        })
    }

    #[allow(clippy::too_many_arguments)]
    fn rebuild_bounded_using(
        path: &Path,
        destination: &Path,
        base_checkpoint: &Path,
        trusted_digest: &[u8; 32],
        limits: SpillLimits,
        tracker: Option<&crate::publication_outcome::ManagedTracker>,
        hooks: &mut BoundedHooks<'_>,
    ) -> io::Result<[u8; 32]> {
        Self::rebuild_spilling(
            path,
            destination,
            Some((base_checkpoint, trusted_digest)),
            limits,
            tracker,
            hooks,
        )
    }

    fn rebuild_spilling(
        path: &Path,
        destination: &Path,
        base: Option<(&Path, &[u8; 32])>,
        limits: SpillLimits,
        tracker: Option<&crate::publication_outcome::ManagedTracker>,
        hooks: &mut BoundedHooks<'_>,
    ) -> io::Result<[u8; 32]> {
        let path = fs::canonicalize(path)?;
        for name in ["store.lock", "records.log"] {
            if !fs::metadata(path.join(name))?.is_file() {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "existing store file is not regular",
                ));
            }
        }
        let base = base
            .map(|(checkpoint, digest)| {
                if !fs::symlink_metadata(checkpoint)?.file_type().is_file() {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidInput,
                        "base checkpoint must be a regular non-symlink file",
                    ));
                }
                Ok((fs::canonicalize(checkpoint)?, digest))
            })
            .transpose()?;
        let parent = crate::backup::parent_directory(destination)?;
        let destination = fs::canonicalize(parent)?.join(
            destination
                .file_name()
                .expect("parent_directory validates the name"),
        );
        if base
            .as_ref()
            .is_some_and(|(checkpoint, _)| destination == *checkpoint)
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "checkpoint destination overwrites the trusted base",
            ));
        }
        if destination == selection::path(&path)
            || destination == super::automatic::root(&path)
            || destination.starts_with(super::automatic::root(&path))
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "checkpoint destination uses the reserved managed checkpoint namespace",
            ));
        }
        selection::Selection::new(destination.clone(), [0; 32])?;
        let lock_file = OpenOptions::new()
            .read(true)
            .write(true)
            .open(path.join("store.lock"))?;
        let lock_result = fs2::FileExt::try_lock_exclusive(&lock_file);
        #[cfg(test)]
        let lock_result = crate::directory::diagnose_lock_failure(
            lock_result,
            &path.join("store.lock"),
            &lock_file,
            "bounded rebuild store exclusive",
        );
        lock_result?;
        let lock_file = crate::store_lock::StoreLock::acquired(lock_file);
        lock_file.verify_identity(&path)?;
        // A rebuild writes a new selected checkpoint the budget does not reserve.
        super::disk_budget::reject_unbudgeted_writer(&path)?;
        #[cfg(all(test, target_os = "linux"))]
        CAPTURE_BOUNDED_LOCK.with(|capture| {
            if capture.get() {
                BOUNDED_CHILD.with(|slot| {
                    *slot.borrow_mut() = Some(crate::test_support::fork_lock::Child::spawn())
                });
            }
        });
        let admitted_log_length =
            if limits.max_log_bytes.is_some() || limits.max_source_log_read_bytes.is_some() {
                let length = fs::metadata(path.join("records.log"))?.len();
                if limits.max_log_bytes.is_some_and(|max| length > max) {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidInput,
                        "existing log exceeds configured limit",
                    ));
                }
                if let Some(max) = limits.max_source_log_read_bytes {
                    admit_source_log_reads(length, max)?;
                }
                Some(length)
            } else {
                None
            };
        // Malformed selection metadata is rejected before the base is trusted.
        // A valid selection may name a missing checkpoint; the caller-supplied
        // base, not that selection, is the trusted input.
        let initial_selection = selection::load(&path)?;
        if limits.clean_restore_only && initial_selection.is_some() {
            return Err(io::Error::new(
                io::ErrorKind::AlreadyExists,
                "selection already exists",
            ));
        }
        let check_selection = || selection::require_unchanged(&path, &initial_selection);
        crate::checkpoint::require_available_destination(&destination)?;
        let (view, mut replayed, base_key_bytes) = match base {
            Some((checkpoint, digest)) => {
                let prepared = CheckpointView::prepare_locked_with_read_limit(
                    &path,
                    &checkpoint,
                    digest,
                    lock_file.clone(),
                    crate::checkpoint_view::ViewOptions {
                        max_checkpoint_read_bytes: limits.max_base_checkpoint_read_bytes,
                        ..limits.base_checkpoint_limits.into()
                    },
                    (limits.max_log_bytes, limits.max_live_keys),
                    crate::checkpoint_view::TailAdmission::Historical(None),
                )?;
                require_admitted_log_length(admitted_log_length, prepared.suffix().1.end)?;
                let base_key_bytes = prepared.live_key_bytes();
                if limits
                    .max_live_key_bytes
                    .is_some_and(|max| base_key_bytes > max)
                {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidInput,
                        "trusted checkpoint exceeds rebuild live key-byte limit",
                    ));
                }
                let (view, prefix_hash) = prepared.verify()?;
                (Some(view), prefix_hash, base_key_bytes)
            }
            None => (None, Sha256::default(), 0),
        };
        let (prefix, witness, length, base_live, base_peak) = match &view {
            Some(view) => (
                view.log_boundary(),
                view.witnessed_boundary,
                view.log.len()?,
                usize::try_from(view.len()).map_err(|_| {
                    crate::record::invalid_data("checkpoint key count does not fit this platform")
                })?,
                view.historical_peak(),
            ),
            None => {
                let (log, witness) = Log::open_checkpoint_view(&path)?;
                (0, witness, log.len()?, 0, 0)
            }
        };
        require_admitted_log_length(admitted_log_length, length)?;
        // Use the engine's validated boundary while holding the rebuild
        // lock. On Linux commit.state may only be the V3 identity anchor.
        if limits.clean_restore_only && witness != length {
            return Err(crate::record::invalid_data(
                "commit boundary does not match the restored log",
            ));
        }
        if prefix > witness || witness > length {
            return Err(crate::record::invalid_data(
                "checkpoint boundary is outside the witnessed log",
            ));
        }
        let writer = Log::open_checkpoint_writer(&path, witness, length)?;
        if writer.len()? != length {
            return Err(crate::record::invalid_data(
                "log length changed while opening its witness",
            ));
        }
        let mut spill = SpillSession::create(&path, limits, base_live, base_peak, base_key_bytes)?;
        // `visit_records` yields DB02 children only after the outer record is
        // valid, and it yields them in order. Each child is applied before
        // the next one; their value offsets are not collapsed to the outer
        // record offset.
        {
            let mut base_lookup = view.as_ref().map(CheckpointView::lookup);
            writer.visit_records_with_digest_and_limit(
                prefix,
                length,
                witness,
                &mut replayed,
                Some(limits.max_operations),
                |key, location| {
                    spill.push(&key, location, |key| match &mut base_lookup {
                        Some(lookup) => lookup.location(key),
                        None => Ok(None),
                    })
                },
            )?;
        }
        if writer.len()? != length {
            return Err(crate::record::invalid_data(
                "log length changed during suffix replay",
            ));
        }
        let count = u64::try_from(spill.live_count())
            .map_err(|_| io::Error::other("live key count overflow"))?;
        let mut output_limits = limits.checkpoint_limits.unwrap_or_default();
        output_limits.validate()?;
        output_limits.max_file_bytes =
            crate::checkpoint::admit_streaming_size(count, spill.live_key_bytes(), output_limits)?;
        spill.prepare_for_emit()?;
        if length > witness {
            (hooks.before_adopt)()?;
        }
        // Reuse the verified base-prefix hash, extended with the exact bytes
        // consumed by replay. Staged readback compares this full digest with
        // the source again before permitting witness advancement.
        let verified_log = crate::checkpoint::VerifiedLog::from_replay(length, replayed);
        // Keep the old witness until the staged output has passed its
        // size limits and has been read back against the replay digest.
        let pending_tail = (length > witness).then_some(crate::checkpoint::PendingTail {
            witness_boundary: witness,
            check_before_adoption: &check_selection,
            adoption_tracker: tracker.map(|tracker| &tracker.tail_adoption),
        });
        // The staged checkpoint verifies the whole source against verified_log
        // before publication. Recheck the base index before using its entries.
        if let Some(view) = &view {
            view.verify_checkpoint_file()?;
        }
        let peak = spill.peak();
        if peak < spill.live_count() {
            return Err(crate::record::invalid_data(
                "reconstructed peak is below the live key count",
            ));
        }
        let digest = crate::checkpoint::create_streaming_tracked(
            &writer,
            count,
            peak,
            &destination,
            |emit| {
                let emitted = emit_merged(view.as_ref(), &mut spill, emit)?;
                if emitted != count {
                    return Err(crate::record::invalid_data(
                        "rebuilt checkpoint count does not match suffix replay",
                    ));
                }
                Ok(())
            },
            |parent| (hooks.sync_checkpoint_ancestors)(parent),
            crate::checkpoint::StreamingOptions {
                tracker: tracker.map(|tracker| &tracker.checkpoint),
                verified_log,
                limits: Some(output_limits),
                pending_tail,
                inline_values: false,
            },
        )?;
        drop(spill);
        verify_before_selection(&path, &destination, &digest, output_limits, length)?;
        drop(view);
        drop(writer);
        let next = selection::Selection::new(destination, digest)?;
        check_selection()?;
        publish_selection(
            &path,
            &next,
            || (hooks.before_selection_rename)(),
            |parent| (hooks.sync_selection_parent)(parent),
            tracker,
        )?;
        drop(lock_file);
        Ok(digest)
    }
}

fn admit_source_log_reads(length: u64, max: u64) -> io::Result<()> {
    // The initial replay reads the full log, using the verified prefix and
    // the suffix together for a trusted-base rebuild. The staged and published
    // checkpoint checks each hash the full log again. Allow three opens and
    // four witness identity rechecks, including the optional pre-adoption one.
    let identity_bytes = 7 * crate::log::WITNESSED_IDENTITY_READ_BYTES;
    if length
        .checked_mul(3)
        .and_then(|bytes| bytes.checked_add(identity_bytes))
        .is_none_or(|bytes| bytes > max)
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "rebuild source log read byte limit exceeded",
        ));
    }
    Ok(())
}

fn require_admitted_log_length(admitted: Option<u64>, length: u64) -> io::Result<()> {
    if admitted.is_some_and(|expected| expected != length) {
        return Err(crate::record::invalid_data(
            "source log length changed after rebuild admission",
        ));
    }
    Ok(())
}

fn publish_selection(
    store: &Path,
    next: &selection::Selection,
    before_rename: impl FnOnce() -> io::Result<()>,
    sync_parent: impl FnOnce(&Path) -> io::Result<()>,
    tracker: Option<&crate::publication_outcome::ManagedTracker>,
) -> io::Result<()> {
    let local_tracker = crate::publication_outcome::Tracker::default();
    let selection_tracker = tracker.map_or(&local_tracker, |tracker| &tracker.selection);
    selection::publish_tracked(store, next, before_rename, sync_parent, selection_tracker).map_err(
        |error| {
            if !selection_tracker.started() {
                return error;
            }
            io::Error::new(
                error.kind(),
                format!(
                    "managed selection publication may have occurred; recovery required: {error}"
                ),
            )
        },
    )
}

fn verify_before_selection(
    store: &Path,
    checkpoint: &Path,
    digest: &[u8; 32],
    limits: crate::CheckpointViewLimits,
    expected_log_length: u64,
) -> io::Result<()> {
    crate::checkpoint::verify_published_rebuild(
        store,
        checkpoint,
        digest,
        limits,
        expected_log_length,
    )
    .map_err(|error| {
        io::Error::new(
            error.kind(),
            format!("checkpoint was published but managed verification failed: {error}"),
        )
    })
}

fn emit_merged(
    view: Option<&CheckpointView>,
    spill: &mut SpillSession,
    mut emit: impl FnMut(&[u8], crate::log::ValueLocation) -> io::Result<()>,
) -> io::Result<u64> {
    let mut emitted = 0_u64;
    let mut spill_key = Vec::new();
    let mut spill_next = spill.read_latest(&mut spill_key)?;
    let mut emit_live = |key: &[u8], location| {
        emit(key, location)?;
        emitted = emitted
            .checked_add(1)
            .ok_or_else(|| io::Error::other("index count overflow"))?;
        Ok::<_, io::Error>(())
    };
    if let Some(view) = view {
        view.visit_entries(None, None, |key, location| {
            while spill_next.is_some() && spill_key.as_slice() < key {
                if let Some(Some(location)) = spill_next {
                    emit_live(&spill_key, location)?;
                }
                spill_next = spill.read_latest(&mut spill_key)?;
            }
            if let Some(state) = spill_next.filter(|_| spill_key.as_slice() == key) {
                if let Some(location) = state {
                    emit_live(key, location)?;
                }
                spill_next = spill.read_latest(&mut spill_key)?;
            } else {
                emit_live(key, location)?;
            }
            Ok(ControlFlow::Continue(()))
        })?;
    }
    while let Some(state) = spill_next {
        if let Some(location) = state {
            emit_live(&spill_key, location)?;
        }
        spill_next = spill.read_latest(&mut spill_key)?;
    }
    Ok(emitted)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::publication_outcome::track_managed_rebuild;
    use crate::test_support::pause_bounded_rebuild;
    use crate::{ManagedRebuildFailure, Store};
    use std::io::{BufRead, Write};
    use std::os::unix::fs::FileExt;
    use std::path::PathBuf;
    use std::process::{Command, Stdio};
    use std::sync::mpsc;
    use std::time::Duration;

    fn small_limits() -> SpillLimits {
        SpillLimits::new(1, 4096, 32 << 20, 2, 10_000).unwrap()
    }

    fn witness_bytes(path: &Path) -> Vec<u8> {
        let log = fs::read(path.join("records.log")).unwrap();
        if log.starts_with(b"EMDALOG3") {
            let file = fs::File::open(path.join("records.log")).unwrap();
            let mut buffer = vec![0_u8; 128];
            let count = rustix::fs::fgetxattr(&file, "user.db.commit.v3", &mut buffer).unwrap();
            buffer[..count].to_vec()
        } else {
            fs::read(path.join("commit.state")).unwrap()
        }
    }

    fn restore_witness(path: &Path, bytes: &[u8]) {
        let log = fs::read(path.join("records.log")).unwrap();
        if log.starts_with(b"EMDALOG3") {
            let file = OpenOptions::new()
                .write(true)
                .open(path.join("records.log"))
                .unwrap();
            rustix::fs::fsetxattr(
                &file,
                "user.db.commit.v3",
                bytes,
                rustix::fs::XattrFlags::REPLACE,
            )
            .unwrap();
            file.sync_all().unwrap();
        } else {
            let mut file = OpenOptions::new()
                .write(true)
                .truncate(true)
                .open(path.join("commit.state"))
                .unwrap();
            file.write_all(bytes).unwrap();
            file.sync_all().unwrap();
        }
    }

    fn log_id(path: &Path) -> [u8; 16] {
        let log = fs::read(path.join("records.log")).unwrap();
        let header = log[..crate::witness::LOG_HEADER_SIZE].try_into().unwrap();
        if log.starts_with(b"EMDALOG3") {
            crate::metadata_witness::parse_header(&header).unwrap()
        } else {
            crate::witness::parse_header(&header).unwrap()
        }
    }

    fn boundary_of(bytes: &[u8], id: &[u8; 16]) -> u64 {
        let bytes: &[u8; crate::witness::WITNESS_SIZE] = bytes.try_into().unwrap();
        crate::witness::decode(bytes, id).unwrap()
    }

    fn publish_bounded(
        path: &Path,
        destination: &Path,
        base: &Path,
        digest: &[u8; 32],
    ) -> Result<[u8; 32], ManagedRebuildFailure> {
        let limits = small_limits();
        CheckpointStore::rebuild_managed_selection_bounded_detailed(
            path,
            destination,
            base,
            digest,
            limits.max_chunk_keys,
            limits.max_chunk_key_bytes,
            limits.max_spill_bytes,
            limits.max_merge_fan_in,
            limits.max_operations,
        )
    }

    fn retry<T>(mut operation: impl FnMut() -> io::Result<T>) -> io::Result<T> {
        let mut last = None;
        for _ in 0..100 {
            match operation() {
                Ok(value) => return Ok(value),
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => {
                    last = Some(error);
                    std::thread::sleep(Duration::from_millis(20));
                }
                Err(error) => return Err(error),
            }
        }
        Err(last.expect("retry observed a lock conflict"))
    }

    #[test]
    fn bounded_store_lock_failure_diagnostic() {
        use std::os::unix::fs::MetadataExt;
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join("store");
        let base = root.path().join("base");
        let store = Store::open(&path).unwrap();
        let digest = store.checkpoint_to(&base).unwrap();
        let lock_path = path.join("store.lock");
        let metadata = fs::metadata(&lock_path).unwrap();
        let result = publish_bounded(&path, &root.path().join("rebuilt"), &base, &digest);
        assert!(
            matches!(result, Err(ManagedRebuildFailure::NotPublished(ref e)) if e.kind() == io::ErrorKind::WouldBlock)
        );
        assert_eq!(
            crate::directory::take_lock_diagnostic(),
            Some((
                fs::canonicalize(&lock_path).unwrap(),
                "bounded rebuild store exclusive".into(),
                Some((metadata.dev(), metadata.ino()))
            ))
        );
    }

    #[test]
    fn bounded_rebuild_log_limit_rejects_before_publication_and_accepts_exact_size() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("store");
        let base = directory.path().join("base");
        let destination = directory.path().join("rebuilt");
        let store = Store::open(&path).unwrap();
        store.put(b"base", b"value").unwrap();
        let digest = store.checkpoint_to(&base).unwrap();
        store.put(b"tail", b"value").unwrap();
        drop(store);
        let log = fs::read(path.join("records.log")).unwrap();
        let witness = witness_bytes(&path);
        let run = |cap| {
            CheckpointStore::rebuild_managed_selection_bounded_with_log_limit_detailed(
                &path,
                &destination,
                &base,
                &digest,
                1,
                4096,
                32 << 20,
                2,
                10_000,
                cap,
            )
        };
        assert!(matches!(
            run(log.len() as u64 - 1),
            Err(ManagedRebuildFailure::NotPublished(_))
        ));
        assert!(!destination.exists());
        assert!(!selection::path(&path).exists());
        assert_eq!(fs::read(path.join("records.log")).unwrap(), log);
        assert_eq!(witness_bytes(&path), witness);
        run(log.len() as u64).unwrap();
        let reopened = CheckpointStore::open_managed(&path).unwrap();
        assert_eq!(reopened.get(b"base").unwrap(), Some(b"value".to_vec()));
        assert_eq!(reopened.get(b"tail").unwrap(), Some(b"value".to_vec()));
    }

    #[test]
    fn log_limited_rebuild_still_rejects_corrupt_superseded_history() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("store");
        let base = directory.path().join("base");
        let destination = directory.path().join("rebuilt");
        let store = Store::open(&path).unwrap();
        store.put(b"key", b"old-unique-value").unwrap();
        store.put(b"key", b"new").unwrap();
        let digest = store.checkpoint_to(&base).unwrap();
        drop(store);
        let log_path = path.join("records.log");
        let mut log = fs::read(&log_path).unwrap();
        let offset = log
            .windows(b"old-unique-value".len())
            .position(|w| w == b"old-unique-value")
            .unwrap();
        log[offset] ^= 1;
        fs::write(&log_path, &log).unwrap();
        let result = CheckpointStore::rebuild_managed_selection_bounded_with_log_limit_detailed(
            &path,
            &destination,
            &base,
            &digest,
            1,
            4096,
            32 << 20,
            2,
            10_000,
            log.len() as u64,
        );
        assert!(matches!(
            result,
            Err(ManagedRebuildFailure::NotPublished(_))
        ));
        assert!(!destination.exists());
        assert_eq!(fs::read(log_path).unwrap(), log);
    }

    #[test]
    fn bounded_rebuild_classifies_publication_and_keeps_the_lock_through_selection() {
        bounded_rebuild_fixture(false);
    }

    fn bounded_rebuild_fixture(
        #[cfg_attr(not(target_os = "linux"), allow(unused_variables))] fork: bool,
    ) {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("store");
        let base = directory.path().join("base");
        let store = Store::open(&path).unwrap();
        store.put(b"safe", b"acked").unwrap();
        let digest = store.checkpoint_to(&base).unwrap();
        #[cfg(target_os = "linux")]
        let child = fork.then(crate::test_support::fork_lock::Child::spawn);
        drop(store);
        #[cfg(target_os = "linux")]
        if let Some(child) = child {
            crate::test_support::fork_lock::check_reopened(&path, child);
        }
        let store = Store::open(&path).unwrap();
        store.put(b"tail", b"one").unwrap();
        store.put(b"tail", b"two").unwrap();
        #[cfg(target_os = "linux")]
        let child = fork.then(crate::test_support::fork_lock::Child::spawn);
        drop(store);
        #[cfg(target_os = "linux")]
        if let Some(child) = child {
            crate::test_support::fork_lock::check_reopened(&path, child);
            drop(Store::open(&path).unwrap());
        }
        let destination = directory.path().join("published");
        let failure = track_managed_rebuild(|tracker| {
            let mut before_adopt = || Ok(());
            let mut sync_checkpoint =
                |_parent: &Path| Err(io::Error::other("injected checkpoint sync"));
            let mut before_selection = || Ok(());
            let mut sync_selection = |parent: &Path| selection::sync_ancestors(parent);
            let mut hooks = BoundedHooks {
                before_adopt: &mut before_adopt,
                sync_checkpoint_ancestors: &mut sync_checkpoint,
                before_selection_rename: &mut before_selection,
                sync_selection_parent: &mut sync_selection,
            };
            CheckpointStore::rebuild_bounded_using(
                &path,
                &destination,
                &base,
                &digest,
                small_limits(),
                Some(tracker),
                &mut hooks,
            )
        })
        .unwrap_err();
        assert!(
            matches!(failure, ManagedRebuildFailure::CheckpointOutcomeUnknown(_)),
            "checkpoint sync hook was not classified as uncertain: {failure:?}"
        );
        assert!(destination.is_file());
        assert!(!selection::path(&path).exists());

        let replacement = directory.path().join("next");
        let mut saw_lock = false;
        let failure = track_managed_rebuild(|tracker| {
            let mut before_adopt = || Ok(());
            let mut sync_checkpoint = |parent: &Path| selection::sync_ancestors(parent);
            let mut before_selection = || {
                let error = match Store::open(&path) {
                    Ok(_) => panic!("store lock was not held through selection"),
                    Err(error) => error,
                };
                assert_eq!(error.kind(), io::ErrorKind::WouldBlock);
                saw_lock = true;
                Err(io::Error::other("injected before selection rename"))
            };
            let mut sync_selection = |parent: &Path| selection::sync_ancestors(parent);
            let mut hooks = BoundedHooks {
                before_adopt: &mut before_adopt,
                sync_checkpoint_ancestors: &mut sync_checkpoint,
                before_selection_rename: &mut before_selection,
                sync_selection_parent: &mut sync_selection,
            };
            CheckpointStore::rebuild_bounded_using(
                &path,
                &replacement,
                &base,
                &digest,
                small_limits(),
                Some(tracker),
                &mut hooks,
            )
        })
        .unwrap_err();
        if let ManagedRebuildFailure::NotPublished(error) = &failure {
            crate::test_support::report_lock_error(&path, "bounded second rebuild", error);
        }
        assert!(saw_lock, "selection hook was not reached: {failure:?}");
        assert!(matches!(
            failure,
            ManagedRebuildFailure::CheckpointOutcomeUnknown(error)
                if error.to_string() == "injected before selection rename"
        ));
        assert!(replacement.is_file());
        assert!(!selection::path(&path).exists());

        let adopted = directory.path().join("adopted");
        let witness = witness_bytes(&path);
        let store = Store::open(&path).unwrap();
        store.put(b"pending", b"complete").unwrap();
        drop(store);
        let complete_log = fs::read(path.join("records.log")).unwrap();
        restore_witness(&path, &witness);
        let failure = track_managed_rebuild(|tracker| {
            let mut before_adopt = || Err(io::Error::other("injected before adoption"));
            let mut sync_checkpoint = |parent: &Path| selection::sync_ancestors(parent);
            let mut before_selection = || Ok(());
            let mut sync_selection = |parent: &Path| selection::sync_ancestors(parent);
            let mut hooks = BoundedHooks {
                before_adopt: &mut before_adopt,
                sync_checkpoint_ancestors: &mut sync_checkpoint,
                before_selection_rename: &mut before_selection,
                sync_selection_parent: &mut sync_selection,
            };
            CheckpointStore::rebuild_bounded_using(
                &path,
                &adopted,
                &base,
                &digest,
                small_limits(),
                Some(tracker),
                &mut hooks,
            )
        })
        .unwrap_err();
        assert!(matches!(failure, ManagedRebuildFailure::NotPublished(_)));
        assert!(!adopted.exists());
        assert_eq!(witness_bytes(&path), witness);
        assert_eq!(fs::read(path.join("records.log")).unwrap(), complete_log);

        let failure = track_managed_rebuild(|tracker| {
            let mut before_adopt = || {
                OpenOptions::new()
                    .append(true)
                    .open(path.join("records.log"))?
                    .write_all(&[0])
            };
            let mut sync_checkpoint = |parent: &Path| selection::sync_ancestors(parent);
            let mut before_selection = || Ok(());
            let mut sync_selection = |parent: &Path| selection::sync_ancestors(parent);
            let mut hooks = BoundedHooks {
                before_adopt: &mut before_adopt,
                sync_checkpoint_ancestors: &mut sync_checkpoint,
                before_selection_rename: &mut before_selection,
                sync_selection_parent: &mut sync_selection,
            };
            CheckpointStore::rebuild_bounded_using(
                &path,
                &adopted,
                &base,
                &digest,
                small_limits(),
                Some(tracker),
                &mut hooks,
            )
        })
        .unwrap_err();
        assert!(matches!(failure, ManagedRebuildFailure::NotPublished(_)));
        assert_eq!(witness_bytes(&path), witness);
        assert!(!adopted.exists());
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn bounded_rebuild_fixture_fork_lock_lifetime() {
        if crate::test_support::fork_lock::isolated(
            "checkpoint_store::rebuild::tests::bounded_rebuild_fixture_fork_lock_lifetime",
            "EMDA_BOUNDED_FORK_LIFETIME",
        ) {
            return;
        }
        bounded_rebuild_fixture(true);
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn bounded_acquisition_fork_outcomes() {
        if crate::test_support::fork_lock::isolated(
            "checkpoint_store::rebuild::tests::bounded_acquisition_fork_outcomes",
            "EMDA_BOUNDED_ACQUISITION_FORK",
        ) {
            return;
        }
        for mode in ["success", "cap", "checkpoint", "selection", "panic"] {
            let dir = tempfile::tempdir().unwrap();
            let path = dir.path().join("store");
            let base = dir.path().join("base");
            let destination = dir.path().join("published");
            let store = Store::open(&path).unwrap();
            store.put(b"key", b"value").unwrap();
            let digest = store.checkpoint_to(&base).unwrap();
            drop(store);
            CAPTURE_BOUNDED_LOCK.with(|v| v.set(true));
            let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                track_managed_rebuild(|tracker| {
                    let mut before_adopt = || Ok(());
                    let mut checkpoint = |p: &Path| {
                        if mode == "checkpoint" {
                            Err(io::Error::other("sync"))
                        } else {
                            selection::sync_ancestors(p)
                        }
                    };
                    let mut selection_hook = || {
                        if mode == "panic" {
                            panic!("injected panic");
                        }
                        if mode == "selection" {
                            Err(io::Error::other("selection"))
                        } else {
                            Ok(())
                        }
                    };
                    let mut sync_selection = |p: &Path| selection::sync_ancestors(p);
                    let mut hooks = BoundedHooks {
                        before_adopt: &mut before_adopt,
                        sync_checkpoint_ancestors: &mut checkpoint,
                        before_selection_rename: &mut selection_hook,
                        sync_selection_parent: &mut sync_selection,
                    };
                    let mut limits = small_limits();
                    if mode == "cap" {
                        limits.max_log_bytes = Some(0);
                    }
                    CheckpointStore::rebuild_bounded_using(
                        &path,
                        &destination,
                        &base,
                        &digest,
                        limits,
                        Some(tracker),
                        &mut hooks,
                    )
                })
            }));
            CAPTURE_BOUNDED_LOCK.with(|v| v.set(false));
            match mode {
                "success" => {
                    assert!(result.unwrap().is_ok());
                    assert!(destination.is_file());
                    assert!(selection::path(&path).exists());
                }
                "cap" => {
                    assert!(matches!(
                        result.unwrap(),
                        Err(ManagedRebuildFailure::NotPublished(_))
                    ));
                    assert!(!destination.exists());
                }
                "checkpoint" => {
                    assert!(matches!(
                        result.unwrap(),
                        Err(ManagedRebuildFailure::CheckpointOutcomeUnknown(_))
                    ));
                    assert!(destination.is_file());
                    assert!(!selection::path(&path).exists());
                }
                "selection" => {
                    assert!(matches!(
                        result.unwrap(),
                        Err(ManagedRebuildFailure::CheckpointOutcomeUnknown(error))
                            if error.to_string() == "selection"
                    ));
                    assert!(destination.is_file());
                    assert!(!selection::path(&path).exists());
                }
                "panic" => assert!(result.is_err()),
                _ => unreachable!(),
            }
            let child = BOUNDED_CHILD.with(|v| v.borrow_mut().take().unwrap());
            crate::test_support::fork_lock::check_reopened(&path, child);
            drop(Store::open(&path).unwrap());
        }
    }

    struct AdoptionCase {
        _directory: tempfile::TempDir,
        v2: bool,
        path: PathBuf,
        base: PathBuf,
        digest: [u8; 32],
        metadata: bool,
        id: [u8; 16],
        rolled_back: Vec<u8>,
        complete_log: Vec<u8>,
        anchor: Vec<u8>,
        base_bytes: Vec<u8>,
    }

    impl AdoptionCase {
        fn root(&self) -> &Path {
            self._directory.path()
        }
    }

    fn prepare_unacknowledged_tail(v2: bool) -> Option<AdoptionCase> {
        if !v2 && !cfg!(target_os = "linux") {
            return None;
        }
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("store");
        let base = directory.path().join("base");
        if v2 {
            fs::create_dir(&path).unwrap();
            fs::write(
                path.join("records.log"),
                include_bytes!("../../tests/fixtures/v2-empty-records.log"),
            )
            .unwrap();
            fs::write(
                path.join("commit.state"),
                include_bytes!("../../tests/fixtures/v2-empty-commit.state"),
            )
            .unwrap();
        }
        let store = Store::open(&path).unwrap();
        let metadata = fs::read(path.join("records.log"))
            .unwrap()
            .starts_with(b"EMDALOG3");
        if v2 {
            assert!(!metadata, "v2 fixture opened as V3");
        } else if !metadata {
            return None;
        }
        store.put(b"kept", b"base").unwrap();
        store.put(b"safe", b"acked").unwrap();
        let digest = store.checkpoint_to(&base).unwrap();
        drop(store);

        let rolled_back = witness_bytes(&path);
        let store = Store::open(&path).unwrap();
        store.put(b"p", b"one").unwrap();
        store
            .write_batch(&[
                crate::BatchOperation::Put {
                    key: b"q",
                    value: b"batch",
                },
                crate::BatchOperation::Delete { key: b"safe" },
                crate::BatchOperation::Put {
                    key: b"p",
                    value: b"two",
                },
            ])
            .unwrap();
        store.put(b"r", b"after").unwrap();
        drop(store);
        restore_witness(&path, &rolled_back);

        let complete_log = fs::read(path.join("records.log")).unwrap();
        assert_eq!(
            &complete_log[..8],
            if metadata { b"EMDALOG3" } else { b"EMDALOG2" },
            "v2={v2}"
        );
        let id = log_id(&path);
        assert!(
            boundary_of(&rolled_back, &id) < complete_log.len() as u64,
            "v2={v2}"
        );
        let anchor = fs::read(path.join("commit.state")).unwrap();
        if metadata {
            assert_eq!(
                boundary_of(&anchor, &id),
                crate::witness::LOG_HEADER_SIZE as u64,
                "v2={v2}"
            );
        } else {
            assert_eq!(anchor, rolled_back, "v2={v2}");
        }
        let base_bytes = fs::read(&base).unwrap();
        Some(AdoptionCase {
            _directory: directory,
            v2,
            path,
            base,
            digest,
            metadata,
            id,
            rolled_back,
            complete_log,
            anchor,
            base_bytes,
        })
    }

    fn rebuild_after_substituting_witness(
        case: &AdoptionCase,
        destination: &Path,
    ) -> ManagedRebuildFailure {
        let mut substituted = false;
        let failure = track_managed_rebuild(|tracker| {
            let mut before_adopt = || {
                assert!(!substituted, "v2={}", case.v2);
                substituted = true;
                let length = fs::metadata(case.path.join("records.log"))?.len();
                let installed = crate::witness::encode_for_test(&case.id, length + 1);
                if case.metadata {
                    let file = OpenOptions::new()
                        .write(true)
                        .open(case.path.join("records.log"))?;
                    rustix::fs::fsetxattr(
                        &file,
                        "user.db.commit.v3",
                        &installed,
                        rustix::fs::XattrFlags::REPLACE,
                    )?;
                    file.sync_all()?;
                } else {
                    let file = OpenOptions::new()
                        .read(true)
                        .write(true)
                        .open(case.path.join("commit.state"))?;
                    file.write_all_at(&installed, 0)?;
                    file.sync_all()?;
                }
                Ok(())
            };
            let mut sync_checkpoint = |parent: &Path| selection::sync_ancestors(parent);
            let mut before_selection = || Ok(());
            let mut sync_selection = |parent: &Path| selection::sync_ancestors(parent);
            let mut hooks = BoundedHooks {
                before_adopt: &mut before_adopt,
                sync_checkpoint_ancestors: &mut sync_checkpoint,
                before_selection_rename: &mut before_selection,
                sync_selection_parent: &mut sync_selection,
            };
            CheckpointStore::rebuild_bounded_using(
                &case.path,
                destination,
                &case.base,
                &case.digest,
                small_limits(),
                Some(tracker),
                &mut hooks,
            )
        })
        .unwrap_err();
        if let ManagedRebuildFailure::NotPublished(error) = &failure {
            crate::test_support::report_lock_error(
                &case.path,
                "substituted witness rebuild",
                error,
            );
        }
        assert!(substituted, "v2={} failure={failure:?}", case.v2);
        failure
    }

    fn assert_source_unchanged(case: &AdoptionCase) {
        assert_eq!(
            fs::read(case.path.join("records.log")).unwrap(),
            case.complete_log,
            "v2={}",
            case.v2
        );
        assert_eq!(
            fs::read(&case.base).unwrap(),
            case.base_bytes,
            "v2={}",
            case.v2
        );
    }

    fn assert_conflict_preserved(case: &AdoptionCase, illegal: &[u8]) {
        let on_disk = witness_bytes(&case.path);
        assert_eq!(on_disk, illegal, "v2={}", case.v2);
        assert!(
            boundary_of(&on_disk, &case.id) > case.complete_log.len() as u64,
            "v2={}",
            case.v2
        );
        let log_file = fs::File::open(case.path.join("records.log")).unwrap();
        if case.metadata {
            assert_eq!(
                fs::read(case.path.join("commit.state")).unwrap(),
                case.anchor,
                "v2={}",
                case.v2
            );
            assert!(
                crate::metadata_witness::is_present(&log_file).unwrap(),
                "v2={}",
                case.v2
            );
        } else {
            assert_eq!(
                fs::read(case.path.join("commit.state")).unwrap(),
                illegal,
                "v2={}",
                case.v2
            );
            assert!(
                !crate::metadata_witness::is_present(&log_file).unwrap(),
                "v2={}",
                case.v2
            );
        }
    }

    fn assert_conflict_is_not_published(
        case: &AdoptionCase,
        destination: &Path,
        illegal: &[u8],
        failure: ManagedRebuildFailure,
    ) {
        match failure {
            ManagedRebuildFailure::NotPublished(error) => {
                assert_eq!(
                    error.kind(),
                    io::ErrorKind::InvalidData,
                    "v2={}: {error}",
                    case.v2
                );
                let message = error.to_string();
                assert!(
                    message == "log or commit witness changed while the store was open",
                    "v2={}: {message}",
                    case.v2
                );
            }
            other => panic!("v2={}: {other}", case.v2),
        }
        assert!(!destination.exists(), "v2={}", case.v2);
        assert!(!selection::path(&case.path).exists(), "v2={}", case.v2);
        assert_source_unchanged(case);
        assert_conflict_preserved(case, illegal);
        assert_eq!(
            crate::cleanup_abandoned_staging(&case.path)
                .unwrap()
                .removed_markers,
            0,
            "v2={}",
            case.v2
        );
    }

    fn assert_open_rejects_the_conflicting_boundary(case: &AdoptionCase, illegal: &[u8]) {
        let open_error = match retry(|| Store::open(&case.path)) {
            Ok(_) => panic!("v2={}: open adopted a witness past the log", case.v2),
            Err(error) => error,
        };
        assert_eq!(
            open_error.kind(),
            io::ErrorKind::InvalidData,
            "v2={}: {open_error}",
            case.v2
        );
        assert!(
            open_error
                .to_string()
                .contains("acknowledged commit boundary"),
            "v2={}: {open_error}",
            case.v2
        );
        assert_source_unchanged(case);
        assert_conflict_preserved(case, illegal);
    }

    fn assert_public_retry_does_not_adopt(case: &AdoptionCase, destination: &Path, illegal: &[u8]) {
        let again = publish_bounded(&case.path, destination, &case.base, &case.digest).unwrap_err();
        match again {
            ManagedRebuildFailure::NotPublished(error) => {
                let message = error.to_string();
                assert!(
                    message.contains("outside the log"),
                    "v2={}: {message}",
                    case.v2
                );
                assert!(
                    !message.contains("adoption may have started"),
                    "v2={}: {message}",
                    case.v2
                );
            }
            other => panic!("v2={}: retry repaired or published: {other}", case.v2),
        }
        assert!(!destination.exists(), "v2={}", case.v2);
        assert!(!selection::path(&case.path).exists(), "v2={}", case.v2);
        assert_source_unchanged(case);
        assert_conflict_preserved(case, illegal);
    }

    fn assert_restored_boundary_publishes_the_tail(case: &AdoptionCase) {
        let destination = case.root().join("rebuilt");
        let rebuilt = publish_bounded(&case.path, &destination, &case.base, &case.digest)
            .unwrap_or_else(|error| panic!("v2={}: {error}", case.v2));
        assert_eq!(
            fs::read(case.path.join("records.log")).unwrap(),
            case.complete_log,
            "v2={}",
            case.v2
        );
        assert_eq!(
            witness_bytes(&case.path),
            crate::witness::encode_for_test(&case.id, case.complete_log.len() as u64),
            "v2={}",
            case.v2
        );
        if case.metadata {
            assert_eq!(
                fs::read(case.path.join("commit.state")).unwrap(),
                case.anchor,
                "v2={}",
                case.v2
            );
        }
        let reopened = retry(|| CheckpointStore::open_managed(&case.path)).unwrap();
        assert_eq!(reopened.overlay_keys().unwrap(), 0, "v2={}", case.v2);
        assert_eq!(
            reopened.get(b"kept").unwrap().as_deref(),
            Some(&b"base"[..])
        );
        assert!(reopened.get(b"safe").unwrap().is_none());
        assert_eq!(reopened.get(b"p").unwrap().as_deref(), Some(&b"two"[..]));
        assert_eq!(reopened.get(b"q").unwrap().as_deref(), Some(&b"batch"[..]));
        assert_eq!(reopened.get(b"r").unwrap().as_deref(), Some(&b"after"[..]));
        drop(reopened);
        let reference = case.root().join("reference");
        let store = retry(|| Store::open(&case.path)).unwrap();
        let reference_digest = store.checkpoint_to(&reference).unwrap();
        drop(store);
        assert_eq!(rebuilt, reference_digest, "v2={}", case.v2);
        assert_eq!(
            fs::read(&destination).unwrap(),
            fs::read(&reference).unwrap(),
            "v2={}",
            case.v2
        );
        assert_eq!(
            crate::cleanup_abandoned_staging(&case.path)
                .unwrap()
                .removed_markers,
            0,
            "v2={}",
            case.v2
        );
    }

    #[test]
    fn exact_output_size_is_admitted_before_rebuild_adoption_hook() {
        for v2 in [true, false] {
            for full in [true, false] {
                let Some(case) = prepare_unacknowledged_tail(v2) else {
                    break;
                };
                let destination = case.root().join("rebuilt");
                let base = (!full).then_some((case.base.as_path(), &case.digest));
                // Four entries with seven key bytes and 100 framing bytes.
                let exact = 100 + 4 * 18 + 7;
                let rebuild = |max_file_bytes, before_adopt: &mut dyn FnMut() -> io::Result<()>| {
                    let mut limits = small_limits();
                    limits.checkpoint_limits = Some(crate::CheckpointViewLimits {
                        max_file_bytes,
                        ..Default::default()
                    });
                    track_managed_rebuild(|tracker| {
                        with_standard_hooks(|standard| {
                            let mut hooks = BoundedHooks {
                                before_adopt,
                                sync_checkpoint_ancestors: standard.sync_checkpoint_ancestors,
                                before_selection_rename: standard.before_selection_rename,
                                sync_selection_parent: standard.sync_selection_parent,
                            };
                            CheckpointStore::rebuild_spilling(
                                &case.path,
                                &destination,
                                base,
                                limits,
                                Some(tracker),
                                &mut hooks,
                            )
                        })
                    })
                };
                let failure = rebuild(exact - 1, &mut || {
                    panic!("oversized output reached adoption")
                });
                assert!(
                    matches!(failure, Err(ManagedRebuildFailure::NotPublished(error))
                    if error.kind() == io::ErrorKind::InvalidInput
                        && error.to_string() == "checkpoint exceeds configured file size limit")
                );
                assert_source_unchanged(&case);
                assert_eq!(witness_bytes(&case.path), case.rolled_back);
                assert!(!destination.exists());
                assert!(!selection::path(&case.path).exists());
                assert_no_staged_markers(&case.path);
                assert_no_staged_markers(case.root());

                let digest = rebuild(exact, &mut || Ok(())).unwrap();
                assert_eq!(destination.metadata().unwrap().len(), exact);
                let reference = case.root().join("reference");
                let store = retry(|| Store::open(&case.path)).unwrap();
                assert_eq!(store.checkpoint_to(&reference).unwrap(), digest);
                assert_eq!(fs::read(destination).unwrap(), fs::read(reference).unwrap());
            }
        }
    }

    // Before staging, witness verification observes a checksum-valid boundary
    // past the log. It must not rewrite that boundary or publish. V2 keeps the
    // mutable boundary in commit.state. V3 keeps it in the log xattr and leaves
    // the header-sized commit.state anchor unchanged.
    #[test]
    fn substituted_witness_before_adoption_is_not_repaired_or_published() {
        for v2 in [true, false] {
            let Some(case) = prepare_unacknowledged_tail(v2) else {
                continue;
            };
            let rejected = case.root().join("rejected");
            let illegal =
                crate::witness::encode_for_test(&case.id, case.complete_log.len() as u64 + 1);
            let failure = rebuild_after_substituting_witness(&case, &rejected);
            assert_conflict_is_not_published(&case, &rejected, &illegal, failure);
            assert_open_rejects_the_conflicting_boundary(&case, &illegal);
            assert_public_retry_does_not_adopt(&case, &rejected, &illegal);
            restore_witness(&case.path, &case.rolled_back);
            assert_restored_boundary_publishes_the_tail(&case);
        }
    }

    fn encode_hex(bytes: &[u8; 32]) -> String {
        const HEX: &[u8; 16] = b"0123456789abcdef";
        let mut encoded = String::with_capacity(64);
        for byte in bytes {
            encoded.push(HEX[(byte >> 4) as usize] as char);
            encoded.push(HEX[(byte & 0xf) as usize] as char);
        }
        encoded
    }

    fn decode_hex(text: &str) -> [u8; 32] {
        let bytes = text.as_bytes();
        assert_eq!(bytes.len(), 64);
        let mut digest = [0_u8; 32];
        for (index, chunk) in bytes.chunks(2).enumerate() {
            digest[index] = u8::from_str_radix(std::str::from_utf8(chunk).unwrap(), 16).unwrap();
        }
        digest
    }

    #[test]
    fn bounded_rebuild_crash_child() {
        let full_mode = std::env::var("EMDA_FULL_REBUILD_CRASH");
        let full = full_mode.is_ok();
        let Ok(mode) = full_mode.or_else(|_| std::env::var("EMDA_BOUNDED_REBUILD_CRASH")) else {
            return;
        };
        let path = std::path::PathBuf::from(std::env::var("EMDA_BOUNDED_REBUILD_PATH").unwrap());
        let base = (!full).then(|| {
            (
                std::path::PathBuf::from(std::env::var("EMDA_BOUNDED_REBUILD_BASE").unwrap()),
                decode_hex(&std::env::var("EMDA_BOUNDED_REBUILD_DIGEST").unwrap()),
            )
        });
        let destination =
            std::path::PathBuf::from(std::env::var("EMDA_BOUNDED_REBUILD_DEST").unwrap());
        let mut before_adopt = || pause_bounded_rebuild("adopt");
        let mut sync_checkpoint = |parent: &Path| {
            pause_bounded_rebuild("checkpoint")?;
            selection::sync_ancestors(parent)
        };
        let mut before_selection = || pause_bounded_rebuild("selection");
        let mut sync_selection = |parent: &Path| {
            pause_bounded_rebuild("selected")?;
            selection::sync_ancestors(parent)
        };
        let mut hooks = BoundedHooks {
            before_adopt: &mut before_adopt,
            sync_checkpoint_ancestors: &mut sync_checkpoint,
            before_selection_rename: &mut before_selection,
            sync_selection_parent: &mut sync_selection,
        };
        let result = CheckpointStore::rebuild_spilling(
            &path,
            &destination,
            base.as_ref().map(|(path, digest)| (path.as_path(), digest)),
            small_limits(),
            None,
            &mut hooks,
        );
        panic!("bounded rebuild child returned before {mode}: {result:?}");
    }

    #[test]
    fn full_rebuild_process_kills_preserve_witness_and_selection() {
        for v2 in [true, false] {
            for mode in [
                "checkpoint-verified",
                "tail-adopted",
                "checkpoint",
                "selection",
                "selected",
            ] {
                let Some(case) = prepare_unacknowledged_tail(v2) else {
                    break;
                };
                check_staged_rebuild_process_kill(&case, mode, true);
            }
        }
    }

    #[test]
    fn suffix_rebuild_process_kills_preserve_witness_around_tail_adoption() {
        for v2 in [true, false] {
            for mode in ["checkpoint-verified", "tail-adopted"] {
                let Some(case) = prepare_unacknowledged_tail(v2) else {
                    break;
                };
                check_staged_rebuild_process_kill(&case, mode, false);
            }
        }
    }

    #[test]
    fn spill_rebuild_process_kills_preserve_source_and_allow_exact_retry() {
        for v2 in [true, false] {
            for full in [true, false] {
                for mode in ["spill-sidecar-flushed", "spill-merge-written"] {
                    let Some(case) = prepare_unacknowledged_tail(v2) else {
                        break;
                    };
                    check_staged_rebuild_process_kill(&case, mode, full);
                    let format = if case.metadata { "V3" } else { "V2" };
                    let rebuild = if full { "full" } else { "suffix" };
                    println!("{format} {rebuild} {mode}: recovered");
                }
            }
        }
    }

    #[test]
    fn corrupt_spill_intermediates_preserve_source_and_allow_exact_retry() {
        use crate::checkpoint_store::rebuild_spill::corruption::{
            Point, damage_last_merged_key, with_fault,
        };

        for v2 in [true, false] {
            for full in [true, false] {
                for (point, damage, expected_error) in [
                    (
                        Point::SidecarFlushed,
                        damage_flushed_spill_offset as fn(&Path),
                        "spill run entry offset is not packed",
                    ),
                    (
                        Point::MergeVerified,
                        damage_verified_spill_digest as fn(&Path),
                        "spill run checksum mismatch",
                    ),
                    (
                        Point::MergeVerified,
                        damage_last_merged_key as fn(&Path),
                        "spill entry checksum mismatch",
                    ),
                ] {
                    let Some(case) = prepare_unacknowledged_tail(v2) else {
                        break;
                    };
                    let store = retry(|| Store::open(&case.path)).unwrap();
                    let initial =
                        selection::Selection::new(case.base.clone(), case.digest).unwrap();
                    selection::publish(&case.path, &initial, || Ok(()), selection::sync_ancestors)
                        .unwrap();
                    let selection_before = fs::read(selection::path(&case.path)).unwrap();
                    let reference = case.root().join("reference");
                    let expected_digest = store.checkpoint_to(&reference).unwrap();
                    drop(store);
                    let adopted = witness_bytes(&case.path);
                    restore_witness(&case.path, &case.rolled_back);

                    let destination = case.root().join("rebuild");
                    let rebuild = || rebuild_spill_adoption_case(&case, &destination, full);
                    let failure = with_fault(point, damage, rebuild).unwrap_err();
                    let ManagedRebuildFailure::NotPublished(error) = failure else {
                        panic!("{point:?}, full={full}, v2={v2}: {failure}");
                    };
                    assert_eq!(error.kind(), io::ErrorKind::InvalidData, "{error}");
                    assert_eq!(
                        error.to_string(),
                        expected_error,
                        "{point:?}, full={full}, v2={v2}"
                    );
                    assert_eq!(
                        fs::read(case.path.join("records.log")).unwrap(),
                        case.complete_log
                    );
                    assert_eq!(
                        fs::read(case.path.join("commit.state")).unwrap(),
                        case.anchor
                    );
                    assert_eq!(witness_bytes(&case.path), case.rolled_back);
                    assert_eq!(fs::read(&case.base).unwrap(), case.base_bytes);
                    assert_eq!(
                        fs::read(selection::path(&case.path)).unwrap(),
                        selection_before
                    );
                    assert!(!destination.exists());
                    assert!(spill_run_paths(&case.path).is_empty());
                    assert_no_staged_markers(&case.path);
                    assert_no_staged_markers(case.root());

                    assert_eq!(rebuild().unwrap(), expected_digest);
                    assert_eq!(
                        fs::read(&destination).unwrap(),
                        fs::read(reference).unwrap()
                    );
                    assert_eq!(witness_bytes(&case.path), adopted);
                    let selected = selection::load(&case.path).unwrap().unwrap();
                    assert_eq!(
                        selected,
                        selection::Selection::new(
                            fs::canonicalize(&destination).unwrap(),
                            expected_digest
                        )
                        .unwrap()
                    );
                    println!(
                        "{} full={full} {point:?} ({expected_error}): rejected damage and recovered exactly",
                        if v2 { "V2" } else { "V3" }
                    );
                }
            }
        }
    }

    fn rebuild_spill_adoption_case(
        case: &AdoptionCase,
        destination: &Path,
        full: bool,
    ) -> Result<[u8; 32], ManagedRebuildFailure> {
        if full {
            CheckpointStore::rebuild_managed_selection_full_bounded(
                &case.path,
                destination,
                BoundedFullRebuildLimits {
                    max_log_bytes: case.complete_log.len() as u64,
                    max_operations: 7,
                    max_live_keys: 4,
                    max_live_key_bytes: 10,
                    max_chunk_keys: 1,
                    max_chunk_key_bytes: 4096,
                    max_spill_bytes: 32 << 20,
                    max_merge_fan_in: 2,
                },
            )
        } else {
            publish_bounded(&case.path, destination, &case.base, &case.digest)
        }
    }

    #[test]
    fn bounded_rebuild_destination_created_during_replay_leaves_witness_unchanged() {
        for v2 in [true, false] {
            for full in [true, false] {
                let Some(case) = prepare_unacknowledged_tail(v2) else {
                    break;
                };
                let prior = selection::Selection::new(case.base.clone(), case.digest).unwrap();
                selection::publish(&case.path, &prior, || Ok(()), selection::sync_ancestors)
                    .unwrap();
                let destination = case.root().join("occupied");
                let base = (!full).then_some((case.base.as_path(), &case.digest));
                let failure = crate::publication_outcome::track_managed_rebuild(|tracker| {
                    CheckpointStore::rebuild_spilling(
                        &case.path,
                        &destination,
                        base,
                        small_limits(),
                        Some(tracker),
                        &mut BoundedHooks {
                            before_adopt: &mut || {
                                fs::write(&destination, b"occupied during replay")
                            },
                            sync_checkpoint_ancestors: &mut |_| panic!("checkpoint published"),
                            before_selection_rename: &mut || panic!("selection published"),
                            sync_selection_parent: &mut |_| panic!("selection synced"),
                        },
                    )
                })
                .unwrap_err();
                assert_eq!(witness_bytes(&case.path), case.rolled_back, "{failure}");
                assert!(matches!(failure, ManagedRebuildFailure::NotPublished(error)
                    if error.kind() == io::ErrorKind::AlreadyExists));
                assert_eq!(fs::read(&destination).unwrap(), b"occupied during replay");
                assert_eq!(selection::load(&case.path).unwrap(), Some(prior));
                assert_eq!(
                    fs::read(case.path.join("records.log")).unwrap(),
                    case.complete_log
                );
                assert_eq!(
                    fs::read(case.path.join("commit.state")).unwrap(),
                    case.anchor
                );
                assert_eq!(fs::read(&case.base).unwrap(), case.base_bytes);
                assert_no_staged_markers(&case.path);
                assert_no_staged_markers(case.root());

                fs::remove_file(&destination).unwrap();
                let rebuilt = rebuild_spill_adoption_case(&case, &destination, full).unwrap();
                assert_eq!(
                    boundary_of(&witness_bytes(&case.path), &case.id),
                    case.complete_log.len() as u64
                );
                let store = retry(|| Store::open(&case.path)).unwrap();
                let reference = case.root().join("reference");
                assert_eq!(store.checkpoint_to(&reference).unwrap(), rebuilt);
                assert_eq!(
                    fs::read(&destination).unwrap(),
                    fs::read(reference).unwrap()
                );
            }
        }
    }

    #[test]
    fn bounded_rebuild_rechecks_published_checkpoint_and_log_before_selection() {
        for full in [false, true] {
            for (damage, message) in [
                ("checkpoint", "index checkpoint checksum mismatch"),
                ("covered log", "checkpoint does not match log prefix"),
                ("log suffix", "verified checkpoint log length changed"),
                (
                    "witness",
                    "checkpoint boundary is outside the witnessed log",
                ),
            ] {
                let case = prepare_unacknowledged_tail(true).unwrap();
                let prior = selection::Selection::new(case.base.clone(), case.digest).unwrap();
                selection::publish(&case.path, &prior, || Ok(()), selection::sync_ancestors)
                    .unwrap();
                let destination = case.root().join("rebuilt");
                let log = case.path.join("records.log");
                let base = (!full).then_some((case.base.as_path(), &case.digest));
                let failure = track_managed_rebuild(|tracker| {
                    CheckpointStore::rebuild_spilling(
                        &case.path,
                        &destination,
                        base,
                        small_limits(),
                        Some(tracker),
                        &mut BoundedHooks {
                            before_adopt: &mut || Ok(()),
                            sync_checkpoint_ancestors: &mut |parent| {
                                selection::sync_ancestors(parent)?;
                                match damage {
                                    "checkpoint" | "covered log" => {
                                        let file = if damage == "checkpoint" {
                                            &destination
                                        } else {
                                            &log
                                        };
                                        let mut bytes = fs::read(file)?;
                                        *bytes.last_mut().unwrap() ^= 1;
                                        fs::write(file, bytes)?;
                                    }
                                    "log suffix" => {
                                        OpenOptions::new()
                                            .append(true)
                                            .open(&log)?
                                            .write_all(b"x")?;
                                    }
                                    "witness" => restore_witness(&case.path, &case.rolled_back),
                                    _ => unreachable!(),
                                }
                                Ok(())
                            },
                            before_selection_rename: &mut || panic!("selection attempted"),
                            sync_selection_parent: &mut selection::sync_ancestors,
                        },
                    )
                })
                .unwrap_err();
                assert!(
                    matches!(&failure, ManagedRebuildFailure::CheckpointOutcomeUnknown(error)
                        if error.kind() == io::ErrorKind::InvalidData
                            && error.to_string().contains(message)),
                    "{damage}: {failure:?}"
                );
                assert!(destination.is_file());
                assert_eq!(selection::load(&case.path).unwrap(), Some(prior));
                if matches!(damage, "covered log" | "log suffix") {
                    fs::write(&log, &case.complete_log).unwrap();
                }
                let retry_destination = case.root().join("retry");
                rebuild_spill_adoption_case(&case, &retry_destination, full).unwrap();
                let store = retry(|| CheckpointStore::open_managed(&case.path)).unwrap();
                assert_eq!(store.get(b"p").unwrap(), Some(b"two".to_vec()));
                assert_eq!(store.get(b"q").unwrap(), Some(b"batch".to_vec()));
                assert_eq!(store.get(b"safe").unwrap(), None);
            }
        }
    }

    #[test]
    fn managed_rebuild_rejects_source_drift_before_reading_published_checkpoint() {
        for v2 in [true, false] {
            for full in [None, Some(true), Some(false)] {
                for changed_length in [true, false] {
                    let Some(case) = prepare_unacknowledged_tail(v2) else {
                        break;
                    };
                    let prior = selection::Selection::new(case.base.clone(), case.digest).unwrap();
                    selection::publish(&case.path, &prior, || Ok(()), selection::sync_ancestors)
                        .unwrap();
                    let original_selection = fs::read(selection::path(&case.path)).unwrap();
                    let destination = case.root().join("rebuilt");
                    let log = case.path.join("records.log");
                    let length = case.complete_log.len() as u64;
                    let mut after_publication = |parent: &Path| {
                        selection::sync_ancestors(parent)?;
                        if changed_length {
                            OpenOptions::new()
                                .append(true)
                                .open(&log)?
                                .write_all(b"x")?;
                        } else {
                            restore_witness(&case.path, &case.rolled_back);
                        }
                        // A second failure would mask the source error if
                        // verification opened the checkpoint too early.
                        fs::remove_file(&destination)?;
                        Ok(())
                    };
                    let failure = track_managed_rebuild(|tracker| match full {
                        None => CheckpointStore::rebuild_managed_using(
                            &case.path,
                            &destination,
                            |path, check| {
                                Store::open_with_recovery_checks(path, None, None, None, check)
                            },
                            after_publication,
                            || panic!("selection attempted"),
                            |_| panic!("selection synchronized"),
                            Some(tracker),
                        ),
                        Some(full) => {
                            let mut limits = small_limits();
                            limits.max_log_bytes = Some(length);
                            limits.max_source_log_read_bytes =
                                Some(3 * length + 7 * crate::log::WITNESSED_IDENTITY_READ_BYTES);
                            CheckpointStore::rebuild_spilling(
                                &case.path,
                                &destination,
                                (!full).then_some((case.base.as_path(), &case.digest)),
                                limits,
                                Some(tracker),
                                &mut BoundedHooks {
                                    before_adopt: &mut || Ok(()),
                                    sync_checkpoint_ancestors: &mut after_publication,
                                    before_selection_rename: &mut || panic!("selection attempted"),
                                    sync_selection_parent: &mut |_| {
                                        panic!("selection synchronized")
                                    },
                                },
                            )
                        }
                    })
                    .unwrap_err();
                    let expected = if changed_length {
                        "verified checkpoint log length changed"
                    } else {
                        "checkpoint boundary is outside the witnessed log"
                    };
                    assert!(
                        matches!(&failure, ManagedRebuildFailure::CheckpointOutcomeUnknown(error)
                            if error.kind() == io::ErrorKind::InvalidData
                                && error.to_string().ends_with(expected)),
                        "{failure}"
                    );
                    assert_eq!(
                        fs::read(selection::path(&case.path)).unwrap(),
                        original_selection
                    );
                    assert_eq!(fs::read(&case.base).unwrap(), case.base_bytes);
                    assert!(!destination.exists());
                }
            }
        }
    }

    #[test]
    fn bounded_rebuild_rejects_selection_changed_during_replay_or_checkpoint_sync() {
        for v2 in [true, false] {
            for (full, late) in [(true, false), (false, false), (true, true), (false, true)] {
                let Some(case) = prepare_unacknowledged_tail(v2) else {
                    break;
                };
                let prior = selection::Selection::new(case.base.clone(), case.digest).unwrap();
                selection::publish(&case.path, &prior, || Ok(()), selection::sync_ancestors)
                    .unwrap();
                let changed =
                    selection::Selection::new(case.root().join("other"), case.digest).unwrap();
                let replace_selection = || {
                    selection::publish(&case.path, &changed, || Ok(()), selection::sync_ancestors)
                };
                let destination = case.root().join("rebuilt");
                let base = (!full).then_some((case.base.as_path(), &case.digest));
                let result = crate::publication_outcome::track_managed_rebuild(|tracker| {
                    CheckpointStore::rebuild_spilling(
                        &case.path,
                        &destination,
                        base,
                        small_limits(),
                        Some(tracker),
                        &mut BoundedHooks {
                            before_adopt: &mut || if late { Ok(()) } else { replace_selection() },
                            sync_checkpoint_ancestors: &mut |parent| {
                                selection::sync_ancestors(parent)?;
                                if late { replace_selection() } else { Ok(()) }
                            },
                            before_selection_rename: &mut || Ok(()),
                            sync_selection_parent: &mut selection::sync_ancestors,
                        },
                    )
                });
                if late {
                    assert!(
                        matches!(&result, Err(ManagedRebuildFailure::CheckpointOutcomeUnknown(error))
                        if error.kind() == io::ErrorKind::InvalidData),
                        "{result:?}"
                    );
                    assert!(destination.is_file());
                } else {
                    assert_eq!(witness_bytes(&case.path), case.rolled_back, "{result:?}");
                    assert!(
                        matches!(&result, Err(ManagedRebuildFailure::NotPublished(error))
                        if error.kind() == io::ErrorKind::InvalidData),
                        "{result:?}"
                    );
                    assert!(!destination.exists());
                    assert_eq!(
                        fs::read(case.path.join("commit.state")).unwrap(),
                        case.anchor
                    );
                }
                assert_eq!(selection::load(&case.path).unwrap(), Some(changed));
                assert_eq!(
                    fs::read(case.path.join("records.log")).unwrap(),
                    case.complete_log
                );
                assert_eq!(fs::read(&case.base).unwrap(), case.base_bytes);
                assert_no_staged_markers(&case.path);
                assert_no_staged_markers(case.root());

                let retry_destination = case.root().join("retry");
                rebuild_spill_adoption_case(&case, &retry_destination, full).unwrap();
                let store = retry(|| CheckpointStore::open_managed(&case.path)).unwrap();
                assert_eq!(store.get(b"p").unwrap(), Some(b"two".to_vec()));
                assert_eq!(store.get(b"q").unwrap(), Some(b"batch".to_vec()));
                assert_eq!(store.get(b"safe").unwrap(), None);
            }
        }
    }

    fn damage_flushed_spill_offset(path: &Path) {
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .open(path)
            .unwrap();
        let mut offset = [0; 8];
        file.read_exact_at(&mut offset, 0).unwrap();
        assert_eq!(u64::from_le_bytes(offset), 28);
        file.write_all_at(&0_u64.to_le_bytes(), 0).unwrap();
    }

    #[test]
    fn ordinary_rebuild_rechecks_destination_and_selection_before_tail_adoption() {
        use std::cell::Cell;

        for v2 in [true, false] {
            for occupied in [true, false] {
                let Some(case) = prepare_unacknowledged_tail(v2) else {
                    break;
                };
                let destination = case.root().join("rebuilt");
                let selection_path = selection::path(&case.path);
                let conflict = if occupied {
                    &destination
                } else {
                    &selection_path
                };
                let checks = Cell::new(0);
                let failure = crate::publication_outcome::track_managed_rebuild(|tracker| {
                    CheckpointStore::rebuild_managed_using(
                        &case.path,
                        &destination,
                        |path, check| {
                            Store::open_with_recovery_checks(path, None, None, None, || {
                                let previous = checks.replace(checks.get() + 1);
                                if previous == 1 {
                                    fs::write(conflict, b"created during replay")?;
                                }
                                check()
                            })
                        },
                        |_| panic!("checkpoint published"),
                        || panic!("selection published"),
                        |_| panic!("selection synced"),
                        Some(tracker),
                    )
                })
                .unwrap_err();
                assert_eq!(checks.get(), 2);
                assert_eq!(witness_bytes(&case.path), case.rolled_back, "{failure}");
                let expected = if occupied {
                    io::ErrorKind::AlreadyExists
                } else {
                    io::ErrorKind::InvalidData
                };
                assert!(matches!(failure, ManagedRebuildFailure::NotPublished(error)
                    if error.kind() == expected));
                assert_eq!(fs::read(conflict).unwrap(), b"created during replay");
                assert_eq!(
                    fs::read(case.path.join("records.log")).unwrap(),
                    case.complete_log
                );
                assert_eq!(
                    fs::read(case.path.join("commit.state")).unwrap(),
                    case.anchor
                );
                assert_eq!(fs::read(&case.base).unwrap(), case.base_bytes);
                assert_no_staged_markers(case.root());

                fs::remove_file(conflict).unwrap();
                retry(|| CheckpointStore::rebuild_managed_selection(&case.path, &destination))
                    .unwrap();
                assert_eq!(
                    boundary_of(&witness_bytes(&case.path), &case.id),
                    case.complete_log.len() as u64
                );
                let recovered = retry(|| CheckpointStore::open_managed(&case.path)).unwrap();
                assert_eq!(recovered.get(b"p").unwrap(), Some(b"two".to_vec()));
                assert_eq!(recovered.get(b"q").unwrap(), Some(b"batch".to_vec()));
                assert_eq!(recovered.get(b"safe").unwrap(), None);
            }
        }
    }

    #[test]
    fn ordinary_rebuild_preserves_a_replacement_selection() {
        use std::cell::Cell;

        for v2 in [true, false] {
            for late in [false, true] {
                let Some(case) = prepare_unacknowledged_tail(v2) else {
                    break;
                };
                let prior = selection::Selection::new(case.base.clone(), case.digest).unwrap();
                selection::publish(&case.path, &prior, || Ok(()), selection::sync_ancestors)
                    .unwrap();
                let other = case.root().join("other");
                fs::copy(&case.base, &other).unwrap();
                let changed = selection::Selection::new(other, case.digest).unwrap();
                let replace = || {
                    selection::publish(&case.path, &changed, || Ok(()), selection::sync_ancestors)
                };
                let destination = case.root().join("rebuilt");
                let checks = Cell::new(0);
                let result = crate::publication_outcome::track_managed_rebuild(|tracker| {
                    CheckpointStore::rebuild_managed_using(
                        &case.path,
                        &destination,
                        |path, check| {
                            Store::open_with_recovery_checks(path, None, None, None, || {
                                let previous = checks.replace(checks.get() + 1);
                                if previous == 1 && !late {
                                    replace()?;
                                }
                                check()
                            })
                        },
                        |parent| {
                            selection::sync_ancestors(parent)?;
                            if late {
                                replace()?;
                            }
                            Ok(())
                        },
                        || Ok(()),
                        selection::sync_ancestors,
                        Some(tracker),
                    )
                });
                assert_eq!(checks.get(), 2);
                if late {
                    assert!(
                        matches!(&result, Err(ManagedRebuildFailure::CheckpointOutcomeUnknown(error))
                        if error.kind() == io::ErrorKind::InvalidData),
                        "{result:?}"
                    );
                    assert!(destination.is_file());
                } else {
                    assert_eq!(witness_bytes(&case.path), case.rolled_back, "{result:?}");
                    assert!(
                        matches!(&result, Err(ManagedRebuildFailure::NotPublished(error))
                        if error.kind() == io::ErrorKind::InvalidData),
                        "{result:?}"
                    );
                    assert!(!destination.exists());
                    assert_eq!(
                        fs::read(case.path.join("commit.state")).unwrap(),
                        case.anchor
                    );
                }
                assert_eq!(selection::load(&case.path).unwrap(), Some(changed));
                assert_eq!(
                    fs::read(case.path.join("records.log")).unwrap(),
                    case.complete_log
                );
                assert_eq!(fs::read(&case.base).unwrap(), case.base_bytes);
                assert_no_staged_markers(&case.path);
                assert_no_staged_markers(case.root());

                let retry_destination = case.root().join("retry");
                retry(|| {
                    CheckpointStore::rebuild_managed_selection(&case.path, &retry_destination)
                })
                .unwrap();
                let recovered = retry(|| CheckpointStore::open_managed(&case.path)).unwrap();
                assert_eq!(recovered.get(b"p").unwrap(), Some(b"two".to_vec()));
                assert_eq!(recovered.get(b"q").unwrap(), Some(b"batch".to_vec()));
                assert_eq!(recovered.get(b"safe").unwrap(), None);
            }
        }
    }

    fn damage_verified_spill_digest(path: &Path) {
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .open(path)
            .unwrap();
        let offset = file.metadata().unwrap().len() - 1;
        let mut byte = [0];
        file.read_exact_at(&mut byte, offset).unwrap();
        file.write_all_at(&[byte[0] ^ 1], offset).unwrap();
    }

    fn check_staged_rebuild_process_kill(case: &AdoptionCase, mode: &str, full: bool) {
        let store = retry(|| Store::open(&case.path)).unwrap();
        let initial = selection::Selection::new(case.base.clone(), case.digest).unwrap();
        selection::publish(&case.path, &initial, || Ok(()), selection::sync_ancestors).unwrap();
        let selection_before = fs::read(selection::path(&case.path)).unwrap();
        let reference = case.root().join("reference");
        let digest = store.checkpoint_to(&reference).unwrap();
        drop(store);
        let adopted = witness_bytes(&case.path);
        assert_eq!(
            boundary_of(&adopted, &case.id),
            case.complete_log.len() as u64
        );
        restore_witness(&case.path, &case.rolled_back);

        let destination = case.root().join("killed");
        let mut command = Command::new(std::env::current_exe().unwrap());
        command
            .args([
                "--exact",
                "checkpoint_store::rebuild::tests::bounded_rebuild_crash_child",
                "--nocapture",
            ])
            .env("EMDA_BOUNDED_REBUILD_PATH", &case.path)
            .env("EMDA_BOUNDED_REBUILD_DEST", &destination)
            .stdout(Stdio::piped());
        if full {
            command.env("EMDA_FULL_REBUILD_CRASH", mode);
        } else {
            command
                .env("EMDA_BOUNDED_REBUILD_CRASH", mode)
                .env("EMDA_BOUNDED_REBUILD_BASE", &case.base)
                .env("EMDA_BOUNDED_REBUILD_DIGEST", encode_hex(&case.digest));
        }
        let mut child = command.spawn().unwrap();
        let output = child.stdout.take().unwrap();
        let (sender, receiver) = mpsc::channel();
        let reader = std::thread::spawn(move || {
            for line in std::io::BufReader::new(output).lines() {
                let Ok(line) = line else { break };
                if let Some(point) = line.split_once("BOUNDED_REBUILD_BOUNDARY ") {
                    let _ = sender.send(point.1.to_owned());
                    break;
                }
            }
        });
        let reached = receiver.recv_timeout(Duration::from_secs(30));
        let in_spill = matches!(mode, "spill-sidecar-flushed" | "spill-merge-written");
        let cleanup_root = if in_spill || matches!(mode, "selection" | "selected") {
            case.path.as_path()
        } else {
            case.root()
        };
        let busy = reached
            .as_ref()
            .ok()
            .map(|_| crate::cleanup_abandoned_staging(cleanup_root));
        let killed = child.kill();
        let status = child.wait().unwrap();
        reader.join().unwrap();
        assert_eq!(reached.as_deref(), Ok(mode), "v2={} {mode}", case.v2);
        killed.unwrap();
        assert!(!status.success(), "{mode}");
        assert_eq!(
            busy.unwrap().unwrap_err().kind(),
            io::ErrorKind::WouldBlock,
            "{mode}"
        );
        if in_spill {
            let runs = spill_run_paths(&case.path);
            if mode == "spill-sidecar-flushed" {
                assert_eq!(runs.len(), 1);
                let sidecar = fs::read(runs[0].with_extension("off")).unwrap();
                assert_eq!(sidecar.len(), std::mem::size_of::<u64>());
            } else {
                assert_eq!(runs.len(), 3, "two merge inputs and the finished output");
                assert!(runs.iter().all(|run| !run.with_extension("off").exists()));
            }
        }

        assert_eq!(
            fs::read(case.path.join("records.log")).unwrap(),
            case.complete_log,
            "{mode}"
        );
        assert_eq!(fs::read(&case.base).unwrap(), case.base_bytes, "{mode}");
        if case.metadata {
            assert_eq!(
                fs::read(case.path.join("commit.state")).unwrap(),
                case.anchor,
                "{mode}"
            );
        }
        let before_adoption = in_spill || mode == "checkpoint-verified";
        let expected_witness = if before_adoption {
            &case.rolled_back
        } else {
            &adopted
        };
        assert_eq!(&witness_bytes(&case.path), expected_witness, "{mode}");
        let checkpoint = fs::read(reference).unwrap();
        if before_adoption || mode == "tail-adopted" {
            assert!(!destination.exists(), "{mode}");
        } else {
            assert_eq!(fs::read(&destination).unwrap(), checkpoint, "{mode}");
        }
        if mode == "selected" {
            assert_eq!(
                selection::load(&case.path).unwrap(),
                Some(
                    selection::Selection::new(fs::canonicalize(&destination).unwrap(), digest)
                        .unwrap()
                ),
            );
        } else {
            assert_eq!(
                fs::read(selection::path(&case.path)).unwrap(),
                selection_before,
                "{mode}"
            );
        }
        let cleaned = retry(|| crate::cleanup_abandoned_staging(cleanup_root)).unwrap();
        assert!(cleaned.removed_markers > 0, "{mode}");
        if in_spill {
            assert_eq!(cleaned.removed_payloads, 1, "{mode}");
            assert!(spill_run_paths(&case.path).is_empty(), "{mode}");
        }
        retry(|| crate::cleanup_abandoned_staging(case.root())).unwrap();
        retry(|| crate::cleanup_abandoned_staging(&case.path)).unwrap();
        assert_no_staged_markers(case.root());
        assert_no_staged_markers(&case.path);

        let retry_path = case.root().join("retry");
        let rebuilt = rebuild_spill_adoption_case(case, &retry_path, full).unwrap();
        assert_eq!(rebuilt, digest, "{mode}");
        assert_eq!(fs::read(retry_path).unwrap(), checkpoint, "{mode}");
        assert_eq!(witness_bytes(&case.path), adopted, "{mode}");
        let managed = retry(|| CheckpointStore::open_managed(&case.path)).unwrap();
        for (key, value) in [
            (b"kept".as_slice(), Some(b"base".as_slice())),
            (b"p", Some(b"two")),
            (b"q", Some(b"batch")),
            (b"r", Some(b"after")),
            (b"safe", None),
        ] {
            assert_eq!(managed.get(key).unwrap().as_deref(), value, "{mode}");
        }
    }

    fn crash_fixture_initial(
        path: &Path,
        base: &Path,
        selected: &Path,
        managed: bool,
        retry_managed: bool,
        before_drop: impl FnOnce(),
        after_drop: impl FnOnce(&Path),
    ) -> [u8; 32] {
        let store = Store::open(path).unwrap();
        store.put(b"safe", b"acked").unwrap();
        let digest = store.checkpoint_to(base).unwrap();
        before_drop();
        drop(store);
        after_drop(path);
        if managed {
            if retry_managed {
                retry(|| CheckpointStore::rebuild_managed_selection(path, selected)).unwrap();
            } else {
                CheckpointStore::rebuild_managed_selection(path, selected).unwrap();
            }
        }
        digest
    }

    #[test]
    fn crash_boundaries_leave_a_recoverable_store() {
        for mode in ["adopt", "checkpoint", "selection"] {
            let directory = tempfile::tempdir().unwrap();
            let path = directory.path().join("store");
            let base = directory.path().join("base");
            let destination = directory.path().join("rebuilt");
            let digest = crash_fixture_initial(
                &path,
                &base,
                &directory.path().join("selected"),
                mode != "adopt",
                true,
                || {},
                |_| {},
            );
            let witness = witness_bytes(&path);
            let selection_before = fs::read(selection::path(&path)).ok();
            let store = crate::test_support::diagnose_lock(
                &path,
                &format!("crash fixture reopen mode={mode}"),
                Store::open(&path),
            )
            .unwrap();
            store.put(b"one", b"pending-1").unwrap();
            store.put(b"two", b"pending-2").unwrap();
            drop(store);
            if mode == "adopt" {
                restore_witness(&path, &witness);
            }
            let mut child = Command::new(std::env::current_exe().unwrap())
                .args([
                    "--exact",
                    "checkpoint_store::rebuild::tests::bounded_rebuild_crash_child",
                    "--nocapture",
                ])
                .env("EMDA_BOUNDED_REBUILD_CRASH", mode)
                .env("EMDA_BOUNDED_REBUILD_PATH", &path)
                .env("EMDA_BOUNDED_REBUILD_BASE", &base)
                .env("EMDA_BOUNDED_REBUILD_DEST", &destination)
                .env("EMDA_BOUNDED_REBUILD_DIGEST", encode_hex(&digest))
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .spawn()
                .unwrap();
            let output = child.stdout.take().unwrap();
            let (sender, receiver) = mpsc::channel();
            std::thread::spawn(move || {
                for line in std::io::BufReader::new(output).lines() {
                    let Ok(line) = line else { break };
                    if line.contains("BOUNDED_REBUILD_BOUNDARY") {
                        let _ = sender.send(());
                        break;
                    }
                }
            });
            let reached = receiver.recv_timeout(Duration::from_secs(30));
            let cleanup_root = if mode == "checkpoint" {
                directory.path()
            } else {
                path.as_path()
            };
            let busy = crate::cleanup_abandoned_staging(cleanup_root);
            if reached.is_err() {
                let _ = child.kill();
                let _ = child.wait();
                panic!("child did not reach {mode}: {busy:?}");
            }
            assert_eq!(
                busy.unwrap_err().kind(),
                io::ErrorKind::WouldBlock,
                "{mode}"
            );
            if mode == "adopt" {
                assert_eq!(witness_bytes(&path), witness, "{mode}");
                assert!(!destination.exists(), "{mode}");
            } else {
                assert_eq!(
                    fs::read(selection::path(&path)).ok(),
                    selection_before,
                    "{mode}"
                );
                assert!(destination.is_file(), "{mode}");
            }
            child.kill().unwrap();
            child.wait().unwrap();
            let cleaned = retry(|| crate::cleanup_abandoned_staging(cleanup_root)).unwrap();
            assert!(cleaned.removed_markers >= 1, "{mode}");
            if mode == "checkpoint" {
                let spill_cleanup = retry(|| crate::cleanup_abandoned_staging(&path)).unwrap();
                assert!(spill_cleanup.removed_markers >= 1);
                assert_eq!(
                    retry(|| crate::cleanup_abandoned_staging(&path))
                        .unwrap()
                        .removed_markers,
                    0
                );
            }
            if mode == "adopt" {
                assert_eq!(witness_bytes(&path), witness);
                assert!(!destination.exists());
                let recovered = retry(|| Store::open(&path)).unwrap();
                assert_eq!(
                    recovered.get(b"one").unwrap().as_deref(),
                    Some(&b"pending-1"[..])
                );
                assert_eq!(
                    recovered.get(b"two").unwrap().as_deref(),
                    Some(&b"pending-2"[..])
                );
            } else {
                assert_eq!(fs::read(selection::path(&path)).ok(), selection_before);
                assert!(destination.is_file());
                let reopened = retry(|| CheckpointStore::open_managed(&path)).unwrap();
                assert_eq!(
                    reopened.get(b"safe").unwrap().as_deref(),
                    Some(&b"acked"[..])
                );
                assert_eq!(
                    reopened.get(b"one").unwrap().as_deref(),
                    Some(&b"pending-1"[..])
                );
                assert_eq!(
                    reopened.get(b"two").unwrap().as_deref(),
                    Some(&b"pending-2"[..])
                );
            }
        }
    }

    #[derive(Clone, Copy, Debug)]
    enum SpillDamage {
        Truncate,
        EntryTag,
        Key,
        SubstituteRun,
    }

    struct UnacknowledgedSuffix {
        _directory: tempfile::TempDir,
        path: PathBuf,
        base: PathBuf,
        digest: [u8; 32],
        witness: Vec<u8>,
        log: Vec<u8>,
        base_bytes: Vec<u8>,
    }

    fn unacknowledged_suffix_for_spill() -> UnacknowledgedSuffix {
        unacknowledged_suffix_before_drop(|| {}, |_| {})
    }

    fn unacknowledged_suffix_before_drop(
        before_drop: impl FnOnce(),
        after_drop: impl FnOnce(&Path),
    ) -> UnacknowledgedSuffix {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("store");
        let base = directory.path().join("base");
        let store = Store::open(&path).unwrap();
        store.put(b"a", b"base").unwrap();
        let digest = store.checkpoint_to(&base).unwrap();
        before_drop();
        drop(store);
        after_drop(&path);
        let witness = witness_bytes(&path);
        let store =
            crate::test_support::diagnose_lock(&path, "spill fixture reopen", Store::open(&path))
                .unwrap();
        store.put(b"b", b"one").unwrap();
        store.put(b"c", b"two").unwrap();
        drop(store);
        let log = fs::read(path.join("records.log")).unwrap();
        let base_bytes = fs::read(&base).unwrap();
        restore_witness(&path, &witness);
        UnacknowledgedSuffix {
            _directory: directory,
            path,
            base,
            digest,
            witness,
            log,
            base_bytes,
        }
    }

    #[test]
    fn changed_base_checkpoint_after_spill_replay_does_not_advance_witness() {
        let case = unacknowledged_suffix_for_spill();
        let destination = case._directory.path().join("rebuilt");
        let mut damaged = case.base_bytes.clone();
        *damaged.last_mut().unwrap() ^= 1;
        let mut changed_base = false;
        let mut before_adopt = || {
            fs::write(&case.base, &damaged)?;
            changed_base = true;
            Ok(())
        };
        let failure = track_managed_rebuild(|tracker| {
            with_standard_hooks(|standard| {
                let mut hooks = BoundedHooks {
                    before_adopt: &mut before_adopt,
                    sync_checkpoint_ancestors: standard.sync_checkpoint_ancestors,
                    before_selection_rename: standard.before_selection_rename,
                    sync_selection_parent: standard.sync_selection_parent,
                };
                CheckpointStore::rebuild_bounded_using(
                    &case.path,
                    &destination,
                    &case.base,
                    &case.digest,
                    small_limits(),
                    Some(tracker),
                    &mut hooks,
                )
            })
        });
        assert!(changed_base);
        let Err(ManagedRebuildFailure::NotPublished(error)) = failure else {
            panic!("rebuild did not reject the changed checkpoint: {failure:?}");
        };
        assert_eq!(error.kind(), io::ErrorKind::InvalidData);
        assert_eq!(error.to_string(), "index checkpoint checksum mismatch");
        assert_eq!(witness_bytes(&case.path), case.witness);
        assert_eq!(fs::read(case.path.join("records.log")).unwrap(), case.log);
        assert_eq!(fs::read(&case.base).unwrap(), damaged);
        assert!(!destination.exists());
        assert!(!selection::path(&case.path).exists());
        assert_no_staged_markers(&case.path);
        assert_no_staged_markers(case._directory.path());

        fs::write(&case.base, &case.base_bytes).unwrap();
        with_standard_hooks(|hooks| {
            CheckpointStore::rebuild_bounded_using(
                &case.path,
                &destination,
                &case.base,
                &case.digest,
                small_limits(),
                None,
                hooks,
            )
        })
        .unwrap();
        let store = CheckpointStore::open_managed(&case.path).unwrap();
        assert_eq!(store.get(b"c").unwrap(), Some(b"two".to_vec()));
    }

    #[test]
    fn same_length_tail_change_after_replay_does_not_advance_witness_or_publish() {
        for full in [false, true] {
            check_same_length_log_change(full, false);
        }
    }

    #[test]
    fn same_length_covered_log_change_after_replay_does_not_advance_witness_or_publish() {
        check_same_length_log_change(false, true);
    }

    fn check_same_length_log_change(full: bool, replace_prefix: bool) {
        let case = unacknowledged_suffix_for_spill();
        let destination = case._directory.path().join("rebuilt");
        let (key, value) = if replace_prefix {
            (b"a", b"edit".as_slice())
        } else {
            (b"d", b"two".as_slice())
        };
        let replacement = crate::record::encode(crate::record::Operation::Put, key, value).unwrap();
        let offset = if replace_prefix {
            crate::witness::LOG_HEADER_SIZE as u64
        } else {
            (case.log.len() - replacement.len()) as u64
        };
        let log_path = case.path.join("records.log");
        let mut reached_adoption = false;
        let mut change_log = || {
            reached_adoption = true;
            OpenOptions::new()
                .write(true)
                .open(&log_path)?
                .write_all_at(&replacement, offset)
        };
        let failure = track_managed_rebuild(|tracker| {
            with_standard_hooks(|standard| {
                let mut hooks = BoundedHooks {
                    before_adopt: &mut change_log,
                    sync_checkpoint_ancestors: standard.sync_checkpoint_ancestors,
                    before_selection_rename: standard.before_selection_rename,
                    sync_selection_parent: standard.sync_selection_parent,
                };
                CheckpointStore::rebuild_spilling(
                    &case.path,
                    &destination,
                    (!full).then_some((case.base.as_path(), &case.digest)),
                    small_limits(),
                    Some(tracker),
                    &mut hooks,
                )
            })
        });
        assert!(reached_adoption);
        let Err(ManagedRebuildFailure::NotPublished(error)) = failure else {
            panic!("rebuild accepted a changed log: {failure:?}");
        };
        assert_eq!(error.kind(), io::ErrorKind::InvalidData, "{error}");
        assert_eq!(error.to_string(), "checkpoint does not match log prefix");
        assert_eq!(witness_bytes(&case.path), case.witness);
        assert_eq!(fs::read(&case.base).unwrap(), case.base_bytes);
        assert_eq!(
            &fs::read(&log_path).unwrap()[offset as usize..offset as usize + replacement.len()],
            &replacement
        );
        assert!(!destination.exists());
        assert!(!selection::path(&case.path).exists());
        assert_no_staged_markers(&case.path);
        assert_no_staged_markers(case._directory.path());

        fs::write(&log_path, &case.log).unwrap();
        with_standard_hooks(|hooks| {
            CheckpointStore::rebuild_spilling(
                &case.path,
                &destination,
                (!full).then_some((case.base.as_path(), &case.digest)),
                small_limits(),
                None,
                hooks,
            )
        })
        .unwrap();
        let rebuilt = CheckpointStore::open_managed(&case.path).unwrap();
        assert_eq!(
            rebuilt.get(b"c").unwrap().as_deref(),
            Some(b"two".as_slice())
        );
        assert_eq!(rebuilt.get(b"d").unwrap(), None);
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn rebuild_fixtures_reopen_before_inheriting_child_exits() {
        use crate::test_support::fork_lock::{Child, check_reopened, isolated};

        if isolated(
            concat!(
                module_path!(),
                "::rebuild_fixtures_reopen_before_inheriting_child_exits"
            ),
            "EMDA_REBUILD_FIXTURE_FORK_CHILD",
        ) {
            return;
        }
        let child = std::cell::RefCell::new(None);
        let spawn = || *child.borrow_mut() = Some(Child::spawn());
        let check = |path: &Path| check_reopened(path, child.borrow_mut().take().unwrap());
        let fixture = unacknowledged_suffix_before_drop(spawn, check);
        drop(fixture);
        for managed in [false, true] {
            let dir = tempfile::tempdir().unwrap();
            let path = dir.path().join("store");
            crash_fixture_initial(
                &path,
                &dir.path().join("base"),
                &dir.path().join("selected"),
                managed,
                false,
                spawn,
                check,
            );
            drop(Store::open(&path).unwrap());
        }
    }

    #[test]
    fn log_limit_rejection_does_not_adopt_unacknowledged_tail() {
        let fixture = unacknowledged_suffix_for_spill();
        let destination = fixture._directory.path().join("rejected");
        let result = CheckpointStore::rebuild_managed_selection_bounded_with_log_limit_detailed(
            &fixture.path,
            &destination,
            &fixture.base,
            &fixture.digest,
            1,
            4096,
            32 << 20,
            2,
            10_000,
            fixture.log.len() as u64 - 1,
        );
        match result {
            Err(ManagedRebuildFailure::NotPublished(error)) => {
                assert_eq!(error.kind(), io::ErrorKind::InvalidInput);
            }
            other => panic!("unexpected result: {other:?}"),
        }
        assert!(!destination.exists());
        assert!(!selection::path(&fixture.path).exists());
        assert_eq!(witness_bytes(&fixture.path), fixture.witness);
        assert_eq!(
            fs::read(fixture.path.join("records.log")).unwrap(),
            fixture.log
        );
        assert_eq!(fs::read(&fixture.base).unwrap(), fixture.base_bytes);
    }

    fn spill_run_paths(store: &Path) -> Vec<PathBuf> {
        let mut runs = Vec::new();
        for entry in fs::read_dir(store).unwrap().flatten() {
            let name = entry.file_name();
            let name = name.to_string_lossy();
            if !name.starts_with(".emda-stage-v1-d-") || !name.ends_with(".data") {
                continue;
            }
            for file in fs::read_dir(entry.path()).unwrap().flatten() {
                let file_name = file.file_name();
                let file_name = file_name.to_string_lossy();
                if file_name.starts_with("run-") && !file_name.ends_with(".off") {
                    runs.push(file.path());
                }
            }
        }
        runs.sort_unstable();
        runs
    }

    fn corrupt_first_spill_tag(path: &Path) {
        const HEADER: u64 = 28;
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .open(path)
            .unwrap();
        let mut key_len_bytes = [0_u8; 2];
        file.read_exact_at(&mut key_len_bytes, HEADER).unwrap();
        let key_len = u16::from_le_bytes(key_len_bytes) as u64;
        assert!((1..=1024).contains(&key_len), "key length {key_len}");
        let tag_at = HEADER + 2 + key_len;
        let mut tag = [0_u8; 1];
        file.read_exact_at(&mut tag, tag_at).unwrap();
        assert_eq!(tag[0], 1, "expected a live spill entry");
        file.write_all_at(&[0x7f], tag_at).unwrap();
    }

    fn substitute_spill_run(case: &UnacknowledgedSuffix, destination: &Path, full: bool) {
        let foreign = tempfile::tempdir().unwrap();
        let (log, witness) = Log::open_checkpoint_view(&case.path).unwrap();
        let mut records = Vec::new();
        let start = if full { 0 } else { witness };
        log.visit_records(start, Some(witness), |key, location| {
            records.push((key.into_owned(), location));
            Ok(())
        })
        .unwrap();
        assert_eq!(records.len(), if full { 3 } else { 2 });
        assert!(records.iter().all(|(_, location)| location.is_some()));
        let base_live = usize::from(!full);
        let mut spill =
            SpillSession::create(foreign.path(), small_limits(), base_live, base_live, 0).unwrap();
        for ((key, _), (_, location)) in records.iter().zip(records.iter().rev()) {
            spill.push(key, *location, |_| Ok(None)).unwrap();
        }
        spill.prepare_for_emit().unwrap();
        let files = spill_run_paths(foreign.path());
        assert_eq!(files.len(), 1);
        let alternate = files
            .iter()
            .find(|path| path.file_name() == destination.file_name())
            .unwrap();
        let alternate = fs::read(alternate).unwrap();
        let original = fs::read(destination).unwrap();
        assert_eq!(alternate.len(), original.len());
        assert_eq!(alternate[..28], original[..28]);
        assert_ne!(alternate, original);
        fs::write(destination, alternate).unwrap();
    }

    fn assert_no_staged_markers(parent: &Path) {
        let cleaned = retry(|| crate::cleanup_abandoned_staging(parent)).unwrap();
        assert_eq!(cleaned.removed_markers, 0, "{}", parent.display());
        assert_eq!(cleaned.removed_payloads, 0, "{}", parent.display());
    }

    // Damage a finished run after its cursor opens but before emission.
    // Full rebuild waits for emission to succeed before adopting the tail.
    #[test]
    fn damaged_finished_spill_does_not_publish_checkpoint_or_selection() {
        check_damaged_finished_spill(false);
        check_damaged_finished_spill(true);
    }

    fn check_damaged_finished_spill(full: bool) {
        for damage in [
            SpillDamage::Truncate,
            SpillDamage::EntryTag,
            SpillDamage::Key,
            SpillDamage::SubstituteRun,
        ] {
            let case = unacknowledged_suffix_for_spill();
            let destination = case._directory.path().join(format!("rebuilt-{damage:?}"));
            let reference = case._directory.path().join("reference");
            let store = retry(|| Store::open(&case.path)).unwrap();
            let expected = store.checkpoint_to(&reference).unwrap();
            drop(store);
            let adopted = witness_bytes(&case.path);
            restore_witness(&case.path, &case.witness);
            let anchor = fs::read(case.path.join("commit.state")).unwrap();
            let prior = selection::Selection::new(case.base.clone(), case.digest).unwrap();
            selection::publish(&case.path, &prior, || Ok(()), selection::sync_ancestors).unwrap();
            let prior_selection = fs::read(selection::path(&case.path)).unwrap();
            let mut saw_finished_run = false;
            let mut checkpoint_synced = false;
            let mut selection_started = false;
            let mut selection_synced = false;
            let failure = track_managed_rebuild(|tracker| {
                let mut before_adopt = || {
                    assert_eq!(
                        witness_bytes(&case.path),
                        case.witness,
                        "{damage:?} published the witness before spill emission"
                    );
                    assert!(!destination.exists(), "{damage:?}");
                    assert_eq!(
                        fs::read(selection::path(&case.path)).unwrap(),
                        prior_selection
                    );
                    let runs = spill_run_paths(&case.path);
                    assert_eq!(runs.len(), 1, "{damage:?}: {runs:?}");
                    let bytes = fs::read(&runs[0]).unwrap();
                    assert!(bytes.starts_with(b"EMDASP01"), "{damage:?}");
                    assert!(bytes.len() > 60, "{damage:?}");
                    saw_finished_run = true;
                    match damage {
                        SpillDamage::Truncate => {
                            OpenOptions::new()
                                .write(true)
                                .open(&runs[0])
                                .unwrap()
                                .set_len(0)
                                .unwrap();
                        }
                        SpillDamage::EntryTag => corrupt_first_spill_tag(&runs[0]),
                        SpillDamage::Key => {
                            let file = OpenOptions::new().write(true).open(&runs[0]).unwrap();
                            file.write_all_at(b"B", 30).unwrap();
                        }
                        SpillDamage::SubstituteRun => substitute_spill_run(&case, &runs[0], full),
                    }
                    Ok(())
                };
                let mut sync_checkpoint = |parent: &Path| {
                    checkpoint_synced = true;
                    selection::sync_ancestors(parent)
                };
                let mut before_selection = || {
                    selection_started = true;
                    Ok(())
                };
                let mut sync_selection = |parent: &Path| {
                    selection_synced = true;
                    selection::sync_ancestors(parent)
                };
                let mut hooks = BoundedHooks {
                    before_adopt: &mut before_adopt,
                    sync_checkpoint_ancestors: &mut sync_checkpoint,
                    before_selection_rename: &mut before_selection,
                    sync_selection_parent: &mut sync_selection,
                };
                CheckpointStore::rebuild_spilling(
                    &case.path,
                    &destination,
                    (!full).then_some((case.base.as_path(), &case.digest)),
                    small_limits(),
                    Some(tracker),
                    &mut hooks,
                )
            })
            .unwrap_err();
            assert!(saw_finished_run, "{damage:?}: {failure}");
            assert!(!checkpoint_synced, "{damage:?}");
            assert!(!selection_started, "{damage:?}");
            assert!(!selection_synced, "{damage:?}");
            match (damage, failure) {
                (SpillDamage::Truncate, ManagedRebuildFailure::NotPublished(error)) => {
                    assert_eq!(error.kind(), io::ErrorKind::UnexpectedEof, "{error}");
                }
                (
                    SpillDamage::EntryTag | SpillDamage::Key | SpillDamage::SubstituteRun,
                    ManagedRebuildFailure::NotPublished(error),
                ) => {
                    assert_eq!(error.kind(), io::ErrorKind::InvalidData, "{error}");
                    // The merge has prefetched the first entry. Exhaustion
                    // still rehashes the file before anything can publish.
                    assert_eq!(error.to_string(), "spill run checksum mismatch");
                }
                (_, other) => panic!("{damage:?}: {other}"),
            }
            assert!(!destination.exists(), "{damage:?}");
            assert_eq!(
                fs::read(selection::path(&case.path)).unwrap(),
                prior_selection
            );
            assert_eq!(fs::read(case.path.join("records.log")).unwrap(), case.log);
            assert_eq!(fs::read(&case.base).unwrap(), case.base_bytes);
            assert_eq!(fs::read(case.path.join("commit.state")).unwrap(), anchor);
            assert_eq!(
                witness_bytes(&case.path),
                case.witness,
                "{damage:?}: unexpected witness after failed spill read, full={full}"
            );
            assert_no_staged_markers(&case.path);
            assert_no_staged_markers(case._directory.path());
            let rebuilt = with_standard_hooks(|hooks| {
                CheckpointStore::rebuild_spilling(
                    &case.path,
                    &destination,
                    (!full).then_some((case.base.as_path(), &case.digest)),
                    small_limits(),
                    None,
                    hooks,
                )
            })
            .unwrap();
            assert_eq!(rebuilt, expected);
            assert_eq!(
                fs::read(&destination).unwrap(),
                fs::read(reference).unwrap()
            );
            assert_eq!(witness_bytes(&case.path), adopted);
            let recovered = retry(|| CheckpointStore::open_managed(&case.path)).unwrap();
            assert_eq!(
                recovered.get(b"a").unwrap().as_deref(),
                Some(b"base".as_slice())
            );
            assert_eq!(
                recovered.get(b"b").unwrap().as_deref(),
                Some(b"one".as_slice())
            );
            assert_eq!(
                recovered.get(b"c").unwrap().as_deref(),
                Some(b"two".as_slice())
            );
        }
    }
}
