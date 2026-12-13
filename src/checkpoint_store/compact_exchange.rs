//! Blocking checkpoint-store handoff with persistent managed configuration.
use super::{CheckpointCompactionLimits, CheckpointStore, automatic, selection};
use std::fs;
use std::io;
use std::path::Path;

/// Decides which source files may exist before a blocking handoff.
pub(super) type OwnedCheck = fn(&Path) -> io::Result<()>;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum ExchangePoint {
    CopyStaged(crate::witness::LogId),
    CopyPublished,
    SelectionBeforeRename,
    SelectionBeforeSync,
    CandidateReady,
    AfterExchange,
}

pub(super) fn source_directory_is_owned(path: &Path) -> io::Result<()> {
    for entry in fs::read_dir(path)? {
        let entry = entry?;
        let name = entry.file_name();
        let kind = entry.file_type()?;
        let known_file = [
            "store.lock",
            "records.log",
            "commit.state",
            "checkpoint.selection",
            crate::COMPACTED_CHECKPOINT_FILE,
            super::disk_budget::BUDGET_FILE,
            super::disk_budget::BUDGET_TEMP,
        ]
        .iter()
        .any(|allowed| name == *allowed)
            && kind.is_file();
        let automatic = automatic::root(path)
            .file_name()
            .is_some_and(|allowed| name == allowed)
            && kind.is_dir();
        if !known_file && !automatic {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "checkpoint store contains unknown files or symlinks",
            ));
        }
    }
    Ok(())
}

impl CheckpointStore {
    pub(super) fn open_compacted_candidate(
        &self,
        previous: &Path,
        digest: &[u8; 32],
    ) -> io::Result<Self> {
        Self::open_source_using(
            previous,
            super::OpenSource::Explicit(&previous.join(crate::COMPACTED_CHECKPOINT_FILE), digest),
            self.limits(),
            super::RecoveryOptions {
                limits: super::CheckpointRecoveryLimits {
                    max_tail_operations: self.suffix_operation_limit(),
                    ..Default::default()
                },
                max_total_scan_bytes: None,
                defer_prefix: false,
                point_reads: self.point_reads,
            },
            crate::log::Log::open_checkpoint_writer,
            selection::synchronize,
            None,
        )
    }

    /// Consumes this checkpoint-backed store and atomically exchanges it with
    /// a verified compacted sibling on supported Linux filesystems and on
    /// macOS APFS. `previous` must not exist and
    /// must have the same resolved parent as the source. The returned store
    /// stays at the original path; the previous full log remains at `previous`.
    /// The returned digest identifies the new `COMPACTED_CHECKPOINT_FILE` and
    /// must be protected separately for an unmanaged store.
    ///
    /// Managed selection and the enabled/disabled automatic setting are
    /// retained. The operation blocks access, preserves per-open limits, and
    /// requires trusted directories and cooperating current-version clients.
    /// Unknown source files are rejected. Old selections or external
    /// checkpoints may no longer be usable at their previous paths; ordinary
    /// full-log recovery can open the retained copy. A failure after exchange
    /// has an uncertain publication outcome. This is not online compaction,
    /// secure erasure, a total-memory limit or proof of power-loss safety.
    pub fn compact_and_replace(self, previous: impl AsRef<Path>) -> io::Result<(Self, [u8; 32])> {
        self.compact_and_replace_with_hooks(
            previous.as_ref(),
            |_| Ok(()),
            crate::directory::sync_existing,
        )
    }

    /// Consumes this store and classifies candidate-copy and exchange
    /// failures. The handle is consumed even on error. A candidate can be
    /// partly configured, and no new checkpoint digest is returned on error;
    /// coordinate access and reconcile affected paths before retrying.
    /// The replacement checkpoint must fit the configured view limits
    /// before the sibling is published.
    pub fn compact_and_replace_detailed(
        self,
        previous: impl AsRef<Path>,
    ) -> Result<(Self, [u8; 32]), crate::HandoffFailure> {
        self.compact_and_replace_with_limits_detailed(
            previous,
            CheckpointCompactionLimits::default(),
        )
    }

    /// Consumes the store and imposes inclusive source read and replacement log
    /// ceilings before publishing the sibling. A ceiling rejection returns
    /// `NotPublished(InvalidInput)`. Candidate verification reads, including
    /// reopening the replacement for exchange, have separate costs. The
    /// requirements of `compact_and_replace_detailed` apply.
    pub fn compact_and_replace_with_limits_detailed(
        self,
        previous: impl AsRef<Path>,
        limits: CheckpointCompactionLimits,
    ) -> Result<(Self, [u8; 32]), crate::HandoffFailure> {
        self.compact_and_replace_detailed_with_hooks(
            previous.as_ref(),
            limits,
            |_| Ok(()),
            crate::directory::sync_existing,
        )
    }

    fn compact_and_replace_detailed_with_hooks(
        self,
        previous: &Path,
        limits: CheckpointCompactionLimits,
        hook: impl FnMut(ExchangePoint) -> io::Result<()>,
        sync_parent: impl FnOnce(&Path) -> io::Result<()>,
    ) -> Result<(Self, [u8; 32]), crate::HandoffFailure> {
        crate::publication_outcome::track_handoff(|tracker| {
            self.compact_and_replace_tracked(
                previous,
                limits,
                (hook, sync_parent),
                (source_directory_is_owned, None),
                Some(tracker),
            )
        })
    }

    fn compact_and_replace_with_hooks(
        self,
        previous: &Path,
        hook: impl FnMut(ExchangePoint) -> io::Result<()>,
        sync_parent: impl FnOnce(&Path) -> io::Result<()>,
    ) -> io::Result<(Self, [u8; 32])> {
        self.compact_and_replace_tracked(
            previous,
            CheckpointCompactionLimits::default(),
            (hook, sync_parent),
            (source_directory_is_owned, None),
            None,
        )
    }

    /// The blocking handoff. `owned` decides which source files may exist;
    /// economy reclaim passes a check that also knows delta-mode files.
    pub(super) fn compact_and_replace_tracked(
        self,
        previous: &Path,
        limits: CheckpointCompactionLimits,
        (hook, sync_parent): (
            impl FnMut(ExchangePoint) -> io::Result<()>,
            impl FnOnce(&Path) -> io::Result<()>,
        ),
        (owned, stage_parent): (OwnedCheck, Option<&Path>),
        tracker: Option<&crate::publication_outcome::HandoffTracker>,
    ) -> io::Result<(Self, [u8; 32])> {
        // The blocking handoff does not carry or account for the budget.
        self.reject_under_disk_budget("blocking compaction handoff")?;
        let hook = std::cell::RefCell::new(hook);
        let (source, previous, parent) =
            crate::store::compact_exchange::paths(&self.path, previous)?;
        let state = self.read()?;
        let original_selection = state.selection.clone();
        let enabled = state.automatic;
        let protect_pinned_slots = state.protect_pinned_automatic_slots;
        let automatic_scan_limit = state.automatic_checkpoint_log_scan_limit();
        let original_lock = state.view.base.share_store_lock()?;
        original_lock.verify_identity(&source)?;
        if selection::load(&source)? != original_selection {
            return Err(io::Error::other("managed checkpoint selection changed"));
        }
        let configured = automatic::open_existing(&source)?;
        if (configured == Some(true)) != enabled
            || (configured.is_some() && original_selection.is_none())
        {
            return Err(io::Error::other(
                "automatic checkpoint configuration changed",
            ));
        }
        drop(state);
        owned(&source)?;
        let digest = self.compact_to_using(
            &previous,
            limits,
            |log, view, count, (destination, mut options)| {
                options.checkpoint_limits = Some(self.checkpoint_view_limits);
                options.stage_parent = stage_parent.map(Path::to_path_buf);
                options.inline_values = self.delta_inline_values();
                crate::store::compact_checkpoint_with_hooks(
                    log,
                    view,
                    count,
                    (destination, options),
                    crate::directory::sync_existing,
                    || {
                        if let Some(tracker) = tracker {
                            tracker.begin_candidate();
                        }
                        Ok(())
                    },
                    |path| {
                        if stage_parent.is_some() {
                            let file = fs::File::open(path.join("records.log"))?;
                            let id = crate::log::log_identity(&file)?
                                .0
                                .ok_or_else(|| io::Error::other("missing candidate identity"))?;
                            (hook.borrow_mut())(ExchangePoint::CopyStaged(id))?;
                        }
                        Ok(())
                    },
                )
            },
        )?;
        (hook.borrow_mut())(ExchangePoint::CopyPublished)?;
        let mut candidate = self.open_compacted_candidate(&previous, &digest)?;
        candidate.set_transaction_staging_limit(self.transaction_budget_status()?.limit_bytes)?;
        candidate.set_active_transaction_limit(self.transaction_budget_status()?.active_limit)?;
        let snapshot_budget = self.snapshot_budget_status()?;
        candidate.set_snapshot_budget_limits(
            snapshot_budget.active_limit,
            snapshot_budget.block_limit,
            snapshot_budget.key_limit,
            snapshot_budget.key_byte_limit,
        )?;
        candidate.set_active_direct_write_limit(self.direct_write_status().limit)?;
        candidate.set_automatic_checkpoint_slot_protection(protect_pinned_slots)?;
        candidate.set_automatic_checkpoint_log_scan_limit(automatic_scan_limit)?;
        candidate.set_checkpoint_block_cache_limit(
            self.block_cache_limit
                .load(std::sync::atomic::Ordering::Acquire),
        )?;
        self.direct_reads
            .copy_configuration_to(&mut candidate.direct_reads);
        if original_selection.is_some() {
            // The file's final absolute path is used before exchange. Nobody
            // may use this private candidate until its directory is exchanged.
            let next =
                selection::Selection::new(source.join(crate::COMPACTED_CHECKPOINT_FILE), digest)?;
            selection::publish(
                &previous,
                &next,
                || (hook.borrow_mut())(ExchangePoint::SelectionBeforeRename),
                |path| {
                    (hook.borrow_mut())(ExchangePoint::SelectionBeforeSync)?;
                    selection::sync_ancestors(path)
                },
            )?;
            candidate.write()?.selection = Some(next);
            if enabled {
                candidate.enable_automatic_checkpoints()?;
            }
        }
        let candidate_lock = candidate.read()?.view.base.share_store_lock()?;
        original_lock.verify_identity(&source)?;
        candidate_lock.verify_identity(&previous)?;
        (hook.borrow_mut())(ExchangePoint::CandidateReady)?;
        if let Some(tracker) = tracker {
            tracker.begin_exchange();
        }
        crate::store::compact_exchange::exchange(
            &source,
            &previous,
            &original_lock,
            &candidate_lock,
        )?;
        (hook.borrow_mut())(ExchangePoint::AfterExchange).map_err(|error| {
            io::Error::new(
                error.kind(),
                format!("checkpoint-store exchange may have occurred; reopen both paths: {error}"),
            )
        })?;
        sync_parent(&parent).map_err(|error|io::Error::new(error.kind(),format!("checkpoint-store exchange may have occurred; directory synchronization failed: {error}")))?;
        candidate.path = source;
        if let Ok(retired) = self.read() {
            let _ = retired.view.base.set_block_cache_limit(0);
        }
        drop(original_lock);
        drop(self);
        drop(candidate_lock);
        Ok((candidate, digest))
    }
}

#[cfg(all(test, any(target_os = "linux", target_os = "macos")))]
mod tests;
