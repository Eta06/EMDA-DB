//! Experimental byte quota for a delta-mode store: the log plus every other
//! file in the store directory (base checkpoints, delta runs, staged and
//! orphaned files, stages and metadata) must stay within one limit.
//!
//! Appends are admitted against it under the writer gate just before they
//! are written; publications and maintenance reserve the largest size their
//! output can reach before staging it, so concurrent appends and maintenance
//! share one budget. A refusal happens before anything is written.
use super::CheckpointStore;
use std::io;
use std::path::Path;
use std::sync::Arc;

/// Room a reclaim needs for metadata beyond the compacted log and its
/// checkpoint: witness, lock, selection, marker, owner file and staging
/// names. Generous against their actual sizes.
pub(crate) const RECLAIM_METADATA_BYTES: u64 = 64 * 1024;

/// An upper bound of the live data a compacted generation would hold: one
/// put record per live key.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(crate) struct LiveSize {
    pub(crate) keys: u64,
    pub(crate) key_bytes: u64,
    /// Compacted log record bytes: header, key, value and checksum.
    pub(crate) record_bytes: u64,
    /// Bytes of values small enough to be stored inline in an `EMDAIDX2`
    /// checkpoint (`checkpoint::inline_threshold`).
    pub(crate) small_value_bytes: u64,
}

impl LiveSize {
    pub(crate) fn put(key: usize, value: usize) -> Self {
        Self {
            keys: 1,
            key_bytes: key as u64,
            record_bytes: (crate::record::HEADER_SIZE + key + value + crate::record::CHECKSUM_SIZE)
                as u64,
            small_value_bytes: if value <= crate::checkpoint::inline_threshold() {
                value as u64
            } else {
                0
            },
        }
    }

    /// A fold merges base and published runs without the live overlay.
    /// If the old version comes from disk, its inline bytes can still
    /// appear in that output even after a newer overlay write.
    pub(crate) fn replaced(key: usize, value: usize, in_overlay: bool) -> Self {
        let mut released = Self::put(key, value);
        if !in_overlay {
            released.small_value_bytes = 0;
        }
        released
    }

    pub(crate) fn add(self, other: Self) -> Self {
        Self {
            keys: self.keys.saturating_add(other.keys),
            key_bytes: self.key_bytes.saturating_add(other.key_bytes),
            record_bytes: self.record_bytes.saturating_add(other.record_bytes),
            small_value_bytes: self
                .small_value_bytes
                .saturating_add(other.small_value_bytes),
        }
    }

    /// `self - other`, saturating at zero.
    pub(crate) fn less(self, other: Self) -> Self {
        self.since(other)
    }

    pub(crate) fn since(self, earlier: Self) -> Self {
        Self {
            keys: self.keys.saturating_sub(earlier.keys),
            key_bytes: self.key_bytes.saturating_sub(earlier.key_bytes),
            record_bytes: self.record_bytes.saturating_sub(earlier.record_bytes),
            small_value_bytes: self
                .small_value_bytes
                .saturating_sub(earlier.small_value_bytes),
        }
    }

    /// The exact upper bound of a compacted generation holding this data,
    /// with small values also inline in its checkpoint when `inline`.
    pub(crate) fn generation_bytes(self, inline: bool) -> u64 {
        crate::checkpoint::file_bytes(self.keys, self.key_bytes)
            .unwrap_or(u64::MAX)
            .saturating_add(if inline { self.small_value_bytes } else { 0 })
            .saturating_add(self.record_bytes)
            .saturating_add(crate::witness::LOG_HEADER_SIZE as u64)
            .saturating_add(RECLAIM_METADATA_BYTES)
    }
}

/// A mutation's effect on the live bound: puts it adds, and overlay puts it
/// replaces or deletes (already counted, so released).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(crate) struct LiveChange {
    pub(crate) added: LiveSize,
    pub(crate) released: LiveSize,
    /// Overlay tombstones it creates or replaces (keys and key bytes). A
    /// tombstone in the overlay can hide a base or run key that a fold of
    /// the base and runs still writes, so the fold bound counts them.
    pub(crate) tombstones_added: LiveSize,
    pub(crate) tombstones_removed: LiveSize,
}

impl LiveChange {
    pub(crate) fn apply(self, bound: LiveSize) -> LiveSize {
        bound.add(self.added).less(self.released)
    }

    pub(crate) fn apply_tombstones(self, hidden: LiveSize) -> LiveSize {
        hidden
            .add(self.tombstones_added)
            .less(self.tombstones_removed)
    }

    pub(crate) fn then(self, next: Self) -> Self {
        Self {
            added: self.added.add(next.added),
            released: self.released.add(next.released),
            tombstones_added: self.tombstones_added.add(next.tombstones_added),
            tombstones_removed: self.tombstones_removed.add(next.tombstones_removed),
        }
    }

    /// The tombstone change of writing `key` (delete or put) over `prior`,
    /// the key's state in the overlay or earlier in the same group:
    /// `Some(true)` a tombstone, `Some(false)` a put, `None` absent.
    pub(crate) fn tombstone(delete: bool, key: &[u8], prior: Option<bool>) -> Self {
        let one = LiveSize {
            keys: 1,
            key_bytes: key.len() as u64,
            ..LiveSize::default()
        };
        match (delete, prior) {
            (true, Some(true)) | (false, None | Some(false)) => Self::default(),
            (true, _) => Self {
                tombstones_added: one,
                ..Self::default()
            },
            (false, Some(true)) => Self {
                tombstones_removed: one,
                ..Self::default()
            },
        }
    }
}

/// The live change of a batch when replaced versions are looked up: each
/// distinct key adds its last write and releases the version it had before
/// the batch, so earlier writes of a key in the same batch are never counted
/// (they reach the log only). `keys` are the batch's distinct keys, sorted.
/// A failed lookup is returned before anything is appended.
pub(super) fn batch_live_change(
    view: &crate::recovered_view::RecoveredCheckpointView,
    batch: crate::record::batch::BatchLayout<'_>,
    keys: &[&[u8]],
) -> io::Result<LiveChange> {
    // Per key, the last write: whether it deletes, and the put it adds.
    let mut last = Vec::new();
    last.try_reserve_exact(keys.len())
        .map_err(|_| io::Error::other("checkpoint batch reserve allocation failed"))?;
    last.resize(keys.len(), (false, LiveSize::default()));
    for child in batch.operations() {
        let (operation, key, value) = child.fields();
        let index = keys
            .binary_search(&key)
            .map_err(|_| io::Error::other("checkpoint batch key is missing"))?;
        last[index] = match operation {
            crate::record::Operation::Delete => (true, LiveSize::default()),
            _ => (false, LiveSize::put(key.len(), value.len())),
        };
    }
    let mut change = LiveChange::default();
    for (&key, (delete, added)) in keys.iter().zip(last) {
        let overlay = view.overlay.get(key);
        let released = view.location(key)?.map_or_else(LiveSize::default, |old| {
            LiveSize::replaced(key.len(), old.length(), overlay.is_some())
        });
        change = change
            .then(LiveChange {
                added,
                released,
                ..LiveChange::default()
            })
            .then(LiveChange::tombstone(
                delete,
                key,
                overlay.map(Option::is_none),
            ));
    }
    Ok(change)
}

/// How a reservation relates to the reclaim reserve.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum ReserveUse {
    /// A new run: it also grows what a later fold must reserve.
    Run,
    /// A fold: its output is the fold part of the reserve, counted once.
    Fold,
}

#[derive(Default)]
pub(crate) struct QuotaState {
    limit: Option<u64>,
    // Bytes of every store file except the log, as last measured.
    files: u64,
    // Upper bounds held by publications and maintenance in flight.
    reserved: u64,
    // Experimental reclaim reserve (see `set_delta_reclaim_reserve`).
    reserve: bool,
    // Upper bound of live data, recomputed at enable and after each fold.
    bound: LiveSize,
    // Every put admitted since open, to carry the bound across a fold.
    pub(crate) growth: LiveSize,
    // A reclaim in progress may consume the reserve.
    reclaiming: bool,
    // Experimental candidates (see `set_delta_reclaim_reserve_options`).
    fold_bound: bool,
    lookup: bool,
    // Tombstones in the overlay (keys and key bytes), reset when the
    // overlay is published as a run.
    hidden: LiveSize,
    // Folds and reclaims write `EMDAIDX2` with small values inline.
    inline: bool,
}

impl QuotaState {
    // Bytes kept free for the next reclaim: its new generation, plus what a
    // fold reserves first when runs exist (`fold_part`, the base and run
    // files a fold would replace). Only a reclaim may use them.
    fn reserve_bytes(&self, change: LiveChange, fold_files: u64) -> u64 {
        if !self.reserve || self.reclaiming {
            return 0;
        }
        change
            .apply(self.bound)
            .generation_bytes(self.inline)
            .saturating_add(self.fold_part(fold_files, change))
    }

    // What a fold of the current runs reserves and may write: the base and
    // run files it replaces (`fold_files`, zero without runs), or with the
    // experimental `fold_bound` the exact checkpoint length for every key
    // it can write when smaller: the live bound plus overlay tombstones.
    fn fold_part(&self, fold_files: u64, change: LiveChange) -> u64 {
        let live = change.apply(self.bound);
        let hidden = change.apply_tombstones(self.hidden);
        if self.inline && self.reserve && fold_files != 0 {
            // An inline fold can write more than the files it replaces (runs
            // hold no values): every key it can write, each hidden one with
            // at most an inline-sized value.
            let threshold = crate::checkpoint::inline_threshold() as u64;
            return crate::checkpoint::file_bytes(
                live.keys.saturating_add(hidden.keys),
                live.key_bytes.saturating_add(hidden.key_bytes),
            )
            .unwrap_or(u64::MAX)
            .saturating_add(live.small_value_bytes)
            .saturating_add(hidden.keys.saturating_mul(threshold));
        }
        if fold_files == 0 || !(self.reserve && self.fold_bound) {
            return fold_files;
        }
        crate::checkpoint::file_bytes(
            live.keys.saturating_add(hidden.keys),
            live.key_bytes.saturating_add(hidden.key_bytes),
        )
        .map_or(fold_files, |bound| bound.min(fold_files))
    }
}

/// Marks a refusal because the delta-mode byte quota would be exceeded.
#[derive(Debug)]
pub(crate) struct DeltaQuotaExceeded(String);

impl std::fmt::Display for DeltaQuotaExceeded {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for DeltaQuotaExceeded {}

fn exceeded(message: String) -> io::Error {
    io::Error::new(io::ErrorKind::StorageFull, DeltaQuotaExceeded(message))
}

/// Usage counted against the quota.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
#[doc(hidden)]
pub struct DeltaQuotaStatus {
    pub limit: Option<u64>,
    pub log_bytes: u64,
    pub file_bytes: u64,
    pub reserved_bytes: u64,
    /// Bytes kept for the next reclaim (zero unless the reserve is on).
    pub reclaim_reserve_bytes: u64,
    /// The live-data upper bound behind the reserve: keys and record bytes.
    pub live_keys_bound: u64,
    pub live_key_bytes_bound: u64,
    pub live_record_bytes_bound: u64,
}

// Regular files below `directory`, excluding the log, recursing into stages.
pub(super) fn file_bytes(directory: &Path, top: bool) -> io::Result<u64> {
    let mut total = 0_u64;
    for entry in std::fs::read_dir(directory)? {
        let entry = entry?;
        let meta = std::fs::symlink_metadata(entry.path())?;
        if meta.is_dir() {
            total = total.saturating_add(file_bytes(&entry.path(), false)?);
        } else if meta.is_file() && !(top && entry.file_name() == "records.log") {
            total = total.saturating_add(meta.len());
        }
    }
    Ok(total)
}

/// A reservation against the quota, released and remeasured when dropped.
pub(crate) struct QuotaReservation<'a> {
    store: &'a CheckpointStore,
    bytes: u64,
}

impl Drop for QuotaReservation<'_> {
    fn drop(&mut self) {
        if let Ok(mut quota) = self.store.delta_capacity.quota.lock() {
            quota.reserved = quota.reserved.saturating_sub(self.bytes);
        }
        let _ = self.store.remeasure_delta_quota();
    }
}

impl CheckpointStore {
    /// Experimental: limits the log plus every other store file to `limit`
    /// bytes, or removes the limit. Existing usage above a new limit is
    /// kept; further appends and maintenance are refused until it fits.
    #[doc(hidden)]
    pub fn set_delta_quota(&self, limit: Option<u64>) -> io::Result<()> {
        if !self.delta_mode {
            return Err(io::Error::new(
                io::ErrorKind::Unsupported,
                "delta runs need open_managed_with_deltas",
            ));
        }
        let files = file_bytes(&self.path, true)?;
        let mut quota = self
            .delta_capacity
            .quota
            .lock()
            .map_err(|_| io::Error::other("delta quota poisoned"))?;
        quota.limit = limit;
        quota.files = files;
        Ok(())
    }

    /// Experimental: the usage counted against the quota.
    #[doc(hidden)]
    pub fn delta_quota_status(&self) -> io::Result<DeltaQuotaStatus> {
        let log_bytes = self.log.len()?;
        // Taken before the quota lock: it reads the state and the quota
        // itself. Writers lock state then quota, never the reverse.
        let fold_files = self.fold_files_of(&*self.read()?);
        let quota = self
            .delta_capacity
            .quota
            .lock()
            .map_err(|_| io::Error::other("delta quota poisoned"))?;
        Ok(DeltaQuotaStatus {
            limit: quota.limit,
            log_bytes,
            file_bytes: quota.files,
            reserved_bytes: quota.reserved,
            reclaim_reserve_bytes: quota.reserve_bytes(LiveChange::default(), fold_files),
            live_keys_bound: quota.bound.keys,
            live_key_bytes_bound: quota.bound.key_bytes,
            live_record_bytes_bound: quota.bound.record_bytes,
        })
    }

    /// Measures the store files again after files were written or removed.
    pub(super) fn remeasure_delta_quota(&self) -> io::Result<()> {
        if !self.delta_mode {
            return Ok(());
        }
        let limited = self
            .delta_capacity
            .quota
            .lock()
            .map_err(|_| io::Error::other("delta quota poisoned"))?
            .limit
            .is_some();
        if !limited {
            return Ok(());
        }
        let files = file_bytes(&self.path, true)?;
        self.delta_capacity
            .quota
            .lock()
            .map_err(|_| io::Error::other("delta quota poisoned"))?
            .files = files;
        Ok(())
    }

    /// Admits an append that grows the log to `next_log` bytes and the live
    /// bound by `growth`; `fold_files` is `fold_files_of` for the current
    /// runs. The caller holds the writer gate and appends nothing on refusal.
    pub(super) fn admit_delta_append(
        &self,
        next_log: u64,
        growth: LiveChange,
        fold_files: u64,
    ) -> io::Result<()> {
        if !self.delta_mode {
            return Ok(());
        }
        let quota = self
            .delta_capacity
            .quota
            .lock()
            .map_err(|_| io::Error::other("delta quota poisoned"))?;
        let Some(limit) = quota.limit else {
            return Ok(());
        };
        let reserve = quota.reserve_bytes(growth, fold_files);
        let used = next_log
            .saturating_add(quota.files)
            .saturating_add(quota.reserved)
            .saturating_add(reserve);
        if used > limit {
            return Err(exceeded(format!(
                "economy data quota of {limit} bytes would be exceeded: log {next_log}, files {}, reserved {}, reclaim reserve {reserve}",
                quota.files, quota.reserved
            )));
        }
        Ok(())
    }

    /// Records live growth after an append was written.
    pub(super) fn record_live_growth(&self, growth: LiveChange) {
        if !self.delta_mode || growth == LiveChange::default() {
            return;
        }
        if let Ok(mut quota) = self.delta_capacity.quota.lock() {
            quota.bound = growth.apply(quota.bound);
            quota.hidden = growth.apply_tombstones(quota.hidden);
            // Only additions carry across a fold; dropping releases there
            // only overestimates.
            quota.growth = quota.growth.add(growth.added);
        }
    }

    /// Replaces the live bound after a fold: `exact` is what the fold
    /// wrote, plus overlay puts and growth since its capture.
    pub(super) fn set_live_bound(&self, bound: LiveSize) {
        if let Ok(mut quota) = self.delta_capacity.quota.lock() {
            quota.bound = bound;
        }
    }

    pub(super) fn live_growth(&self) -> LiveSize {
        self.delta_capacity
            .quota
            .lock()
            .map(|quota| quota.growth)
            .unwrap_or_default()
    }

    /// Marks a reclaim in progress (it may consume the reserve) or ended.
    pub(super) fn set_reclaiming(&self, reclaiming: bool) {
        if let Ok(mut quota) = self.delta_capacity.quota.lock() {
            quota.reclaiming = reclaiming;
        }
    }

    /// What a fold of the current runs reserves first: the base and run
    /// files it replaces, or zero without runs.
    #[cfg(test)]
    pub(super) fn fold_part_of(&self, state: &super::State) -> io::Result<u64> {
        Ok(self.fold_output_bound(self.fold_files_of(state)))
    }

    /// The base and run files a fold of the current runs replaces, or zero
    /// without runs.
    pub(super) fn fold_files_of(&self, state: &super::State) -> u64 {
        let Some(chain) = state.selection.as_ref().and_then(|s| s.deltas.as_ref()) else {
            return 0;
        };
        let runs: u64 = chain.runs.iter().map(|run| run.file_bytes).sum();
        state.view.base.file_bytes().saturating_add(runs)
    }

    /// The overlay is now empty (published as a run).
    pub(super) fn reset_overlay_tombstones(&self) {
        if let Ok(mut quota) = self.delta_capacity.quota.lock() {
            quota.hidden = LiveSize::default();
        }
    }

    /// The bound a fold reserves and its writer may not exceed: the base and
    /// run files it replaces, or (experimental `fold_bound`, with the reserve
    /// on) the exact checkpoint length for the live bound's keys and key
    /// bytes when that is smaller. A fold writes one entry per live key of
    /// the base and folded runs, and the live bound counts each of them.
    pub(super) fn fold_output_bound(&self, base_and_runs: u64) -> u64 {
        self.delta_capacity
            .quota
            .lock()
            .map_or(base_and_runs, |quota| {
                quota.fold_part(base_and_runs, LiveChange::default())
            })
    }

    /// Whether puts release the previous version found by an index lookup
    /// (experimental `lookup`), not only one still in the overlay.
    pub(super) fn reserve_lookup(&self) -> bool {
        self.delta_capacity
            .quota
            .lock()
            .is_ok_and(|quota| quota.reserve && quota.lookup)
    }

    /// Experimental, opt-in: folds and reclaims write their new base as
    /// `EMDAIDX2`, with values of at most 64 bytes (`inline_threshold`)
    /// inline, so a point read of such a value needs no log read. Every
    /// inline value is matched with the log before publication. Older
    /// binaries refuse `EMDAIDX2`; turning this off and folding or
    /// reclaiming writes `EMDAIDX1` again.
    #[doc(hidden)]
    pub fn set_delta_inline_values(&self, enabled: bool) -> io::Result<()> {
        if !self.delta_mode {
            return Err(io::Error::new(
                io::ErrorKind::Unsupported,
                "inline values need open_managed_with_deltas",
            ));
        }
        let mut quota = self
            .delta_capacity
            .quota
            .lock()
            .map_err(|_| io::Error::other("delta quota poisoned"))?;
        // The reserve's live bound is what bounds an inline fold's output.
        if enabled && !quota.reserve {
            return Err(io::Error::new(
                io::ErrorKind::Unsupported,
                "inline values need the reclaim reserve",
            ));
        }
        quota.inline = enabled;
        self.delta_capacity
            .inline_values
            .store(enabled, std::sync::atomic::Ordering::Release);
        Ok(())
    }

    /// Whether a fold's output may exceed the base and run files it replaces.
    pub(super) fn fold_may_grow(&self) -> bool {
        self.delta_capacity
            .quota
            .lock()
            .is_ok_and(|quota| quota.inline && quota.reserve)
    }

    /// Experimental: independently matches every inline value of the
    /// current base checkpoint with the log record at its location (the same
    /// proof a writer makes before publishing), returning how many were
    /// checked. A mismatch is an error.
    #[doc(hidden)]
    pub fn audit_delta_inline_values(&self) -> io::Result<u64> {
        let state = self.read()?;
        let mut audit = crate::checkpoint::InlineAudit::new(&self.log);
        state
            .view
            .base
            .visit_verified_blocks(|_, location, inline| {
                if let Some(bytes) = inline {
                    audit.push(location, bytes)?;
                }
                Ok(())
            })?;
        audit.finish()
    }

    pub(super) fn delta_inline_values(&self) -> bool {
        self.delta_mode
            && self
                .delta_capacity
                .inline_values
                .load(std::sync::atomic::Ordering::Acquire)
    }

    /// Experimental candidates for the reclaim reserve, for A/B runs:
    /// `fold_bound` bounds a fold's reservation and output by the live
    /// bound; `lookup` releases a replaced or deleted version found in the
    /// base or runs (one index lookup per write, possibly a block read).
    #[doc(hidden)]
    pub fn set_delta_reclaim_reserve_options(
        &self,
        fold_bound: bool,
        lookup: bool,
    ) -> io::Result<()> {
        let mut quota = self
            .delta_capacity
            .quota
            .lock()
            .map_err(|_| io::Error::other("delta quota poisoned"))?;
        quota.fold_bound = fold_bound;
        quota.lookup = lookup;
        Ok(())
    }

    /// Experimental, opt-in: keeps room for the next reclaim in the quota.
    /// Appends and ordinary maintenance are refused when the log, every
    /// store file, reservations in flight and the reserve would exceed the
    /// limit; only a reclaim may use the reserve. The live bound is
    /// computed from the base, runs and overlay. Appends update counters.
    #[doc(hidden)]
    pub fn set_delta_reclaim_reserve(&self, enabled: bool) -> io::Result<()> {
        if !self.delta_mode {
            return Err(io::Error::new(
                io::ErrorKind::Unsupported,
                "the reclaim reserve needs open_managed_with_deltas",
            ));
        }
        let state = self.write()?;
        let bound = if enabled {
            self.live_bound_locked(&state, state.view.base.verified_prefix_directly)?
        } else {
            LiveSize::default()
        };
        let hidden = state
            .view
            .overlay
            .iter()
            .filter(|(_, location)| location.is_none())
            .fold(LiveSize::default(), |hidden, (key, _)| {
                hidden.add(LiveSize {
                    keys: 1,
                    key_bytes: key.len() as u64,
                    ..LiveSize::default()
                })
            });
        let mut quota = self
            .delta_capacity
            .quota
            .lock()
            .map_err(|_| io::Error::other("delta quota poisoned"))?;
        quota.reserve = enabled;
        quota.bound = bound;
        quota.hidden = hidden;
        Ok(())
    }

    // Base and runs merged (exact live entries) plus every overlay put.
    pub(super) fn live_bound_locked(
        &self,
        state: &super::State,
        direct: bool,
    ) -> io::Result<LiveSize> {
        // Buffered prefix verification can evict the index. Keep warming it
        // during reserve initialization unless direct reads preserved it.
        if state.view.deltas.is_empty() {
            if !direct {
                state.view.base.recheck_base_blocks()?;
            }
            return Ok(state
                .view
                .base
                .verified_live_size()
                .add(overlay_puts(&state.view.overlay)));
        }
        let base = state.view.base.for_snapshot();
        let runs: Vec<&super::delta_store::BlockRunRef> =
            state.view.deltas.iter().map(|run| run.as_ref()).collect();
        let mut bound = LiveSize::default();
        super::delta_store::visit_live(&base, &runs, |key, location| {
            bound = bound.add(LiveSize::put(key.len(), location.length()));
            Ok(())
        })?;
        Ok(bound.add(overlay_puts(&state.view.overlay)))
    }

    /// Reserves `bytes` for a file about to be staged, refusing if the log,
    /// the store files, other reservations, these bytes and the reclaim
    /// reserve exceed the quota. `fold_part` is the reserve's fold part now.
    pub(super) fn reserve_delta_quota(
        &self,
        bytes: u64,
        (usage, fold_files): (ReserveUse, u64),
    ) -> io::Result<QuotaReservation<'_>> {
        if self.delta_mode {
            let log = self.log.len()?;
            let mut quota = self
                .delta_capacity
                .quota
                .lock()
                .map_err(|_| io::Error::other("delta quota poisoned"))?;
            if let Some(limit) = quota.limit {
                // A run also grows the next fold's reservation; a fold uses
                // the fold part it was kept for, so it is not counted twice.
                let reserve = match usage {
                    ReserveUse::Run => {
                        quota.reserve_bytes(LiveChange::default(), fold_files + bytes)
                    }
                    ReserveUse::Fold => quota.reserve_bytes(LiveChange::default(), 0),
                };
                let used = log
                    .saturating_add(quota.files)
                    .saturating_add(quota.reserved)
                    .saturating_add(bytes)
                    .saturating_add(reserve);
                if used > limit {
                    return Err(exceeded(format!(
                        "economy data quota of {limit} bytes cannot hold {bytes} more bytes for maintenance: log {log}, files {}, reserved {}, reclaim reserve {reserve}",
                        quota.files, quota.reserved
                    )));
                }
                quota.reserved += bytes;
                return Ok(QuotaReservation { store: self, bytes });
            }
        }
        Ok(QuotaReservation {
            store: self,
            bytes: 0,
        })
    }
}

/// Every put in an overlay, counted as a live record.
pub(super) fn overlay_puts(
    overlay: &std::collections::BTreeMap<Arc<[u8]>, Option<crate::log::ValueLocation>>,
) -> LiveSize {
    overlay
        .iter()
        .filter_map(|(key, location)| location.map(|l| LiveSize::put(key.len(), l.length())))
        .fold(LiveSize::default(), LiveSize::add)
}

#[cfg(test)]
mod tests;
