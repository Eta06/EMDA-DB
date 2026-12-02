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

#[derive(Default)]
pub(crate) struct QuotaState {
    limit: Option<u64>,
    // Bytes of every store file except the log, as last measured.
    files: u64,
    // Upper bounds held by publications and maintenance in flight.
    reserved: u64,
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

    /// Admits an append that grows the log to `next_log` bytes. The caller
    /// holds the writer gate and appends nothing on refusal.
    pub(super) fn admit_delta_append(&self, next_log: u64) -> io::Result<()> {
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
        let used = next_log
            .saturating_add(quota.files)
            .saturating_add(quota.reserved);
        if used > limit {
            return Err(exceeded(format!(
                "economy data quota of {limit} bytes would be exceeded: log {next_log}, files {}, reserved {}",
                quota.files, quota.reserved
            )));
        }
        Ok(())
    }

    /// Reserves `bytes` for a file about to be staged, refusing if the log,
    /// the store files, other reservations and these bytes exceed the quota.
    pub(super) fn reserve_delta_quota(&self, bytes: u64) -> io::Result<QuotaReservation<'_>> {
        if self.delta_mode {
            let log = self.log.len()?;
            let mut quota = self
                .delta_capacity
                .quota
                .lock()
                .map_err(|_| io::Error::other("delta quota poisoned"))?;
            if let Some(limit) = quota.limit {
                let used = log
                    .saturating_add(quota.files)
                    .saturating_add(quota.reserved)
                    .saturating_add(bytes);
                if used > limit {
                    return Err(exceeded(format!(
                        "economy data quota of {limit} bytes cannot hold {bytes} more bytes for maintenance: log {log}, files {}, reserved {}",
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

#[cfg(test)]
mod tests;
