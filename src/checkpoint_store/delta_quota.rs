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
}

impl LiveSize {
    pub(crate) fn put(key: usize, value: usize) -> Self {
        Self {
            keys: 1,
            key_bytes: key as u64,
            record_bytes: (crate::record::HEADER_SIZE + key + value + crate::record::CHECKSUM_SIZE)
                as u64,
        }
    }

    pub(crate) fn add(self, other: Self) -> Self {
        Self {
            keys: self.keys.saturating_add(other.keys),
            key_bytes: self.key_bytes.saturating_add(other.key_bytes),
            record_bytes: self.record_bytes.saturating_add(other.record_bytes),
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
        }
    }

    /// The exact upper bound of a compacted generation holding this data.
    pub(crate) fn generation_bytes(self) -> u64 {
        crate::checkpoint::file_bytes(self.keys, self.key_bytes)
            .unwrap_or(u64::MAX)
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
}

impl LiveChange {
    pub(crate) fn apply(self, bound: LiveSize) -> LiveSize {
        bound.add(self.added).less(self.released)
    }

    pub(crate) fn then(self, next: Self) -> Self {
        Self {
            added: self.added.add(next.added),
            released: self.released.add(next.released),
        }
    }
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
}

impl QuotaState {
    // Bytes kept free for the next reclaim: its new generation, plus what a
    // fold reserves first when runs exist (`fold_part`, the base and run
    // files a fold would replace). Only a reclaim may use them.
    fn reserve_bytes(&self, change: LiveChange, fold_part: u64) -> u64 {
        if !self.reserve || self.reclaiming {
            return 0;
        }
        change
            .apply(self.bound)
            .generation_bytes()
            .saturating_add(fold_part)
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
        let fold_part = self.fold_reserve_part()?;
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
            reclaim_reserve_bytes: quota.reserve_bytes(LiveChange::default(), fold_part),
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
    /// bound by `growth`; `fold_part` is `fold_reserve_part` for the current
    /// runs. The caller holds the writer gate and appends nothing on refusal.
    pub(super) fn admit_delta_append(
        &self,
        next_log: u64,
        growth: LiveChange,
        fold_part: u64,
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
        let reserve = quota.reserve_bytes(growth, fold_part);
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
    pub(super) fn fold_part_of(&self, state: &super::State) -> io::Result<u64> {
        let Some(selected) = &state.selection else {
            return Ok(0);
        };
        let Some(chain) = &selected.deltas else {
            return Ok(0);
        };
        let runs: u64 = chain.runs.iter().map(|run| run.file_bytes).sum();
        Ok(self.fold_output_bound(state.view.base.file_bytes().saturating_add(runs)))
    }

    /// The bound a fold reserves and its writer may not exceed: the base and
    /// run files it replaces, or (experimental `fold_bound`, with the reserve
    /// on) the exact checkpoint length for the live bound's keys and key
    /// bytes when that is smaller. A fold writes one entry per live key of
    /// the base and folded runs, and the live bound counts each of them.
    pub(super) fn fold_output_bound(&self, base_and_runs: u64) -> u64 {
        let Ok(quota) = self.delta_capacity.quota.lock() else {
            return base_and_runs;
        };
        if !(quota.reserve && quota.fold_bound) {
            return base_and_runs;
        }
        crate::checkpoint::file_bytes(quota.bound.keys, quota.bound.key_bytes)
            .map_or(base_and_runs, |bound| bound.min(base_and_runs))
    }

    /// Whether puts release the previous version found by an index lookup
    /// (experimental `lookup`), not only one still in the overlay.
    pub(super) fn reserve_lookup(&self) -> bool {
        self.delta_capacity
            .quota
            .lock()
            .is_ok_and(|quota| quota.reserve && quota.lookup)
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

    fn fold_reserve_part(&self) -> io::Result<u64> {
        let state = self.read()?;
        self.fold_part_of(&state)
    }

    /// Experimental, opt-in: keeps room for the next reclaim in the quota.
    /// Appends and ordinary maintenance are refused when the log, every
    /// store file, reservations in flight and the reserve would exceed the
    /// limit; only a reclaim may use the reserve. The live bound is
    /// computed now from the base, runs and overlay (one pass over their
    /// indexes) and then kept from counters, never by scanning per append.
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
            self.live_bound_locked(&state)?
        } else {
            LiveSize::default()
        };
        let mut quota = self
            .delta_capacity
            .quota
            .lock()
            .map_err(|_| io::Error::other("delta quota poisoned"))?;
        quota.reserve = enabled;
        quota.bound = bound;
        Ok(())
    }

    // Base and runs merged (exact live entries) plus every overlay put.
    pub(super) fn live_bound_locked(&self, state: &super::State) -> io::Result<LiveSize> {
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
        (usage, fold_part): (ReserveUse, u64),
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
                        quota.reserve_bytes(LiveChange::default(), fold_part + bytes)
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
