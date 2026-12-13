//! Verified separate-copy compaction from a checkpoint-backed index.
use super::compact::GroupedCopy;
use super::{Log, Store, backup, record};
use crate::checkpoint_view::CheckpointViewLimits;
use crate::log::{LiveKey, LogReadAhead, ValueLocation};
use crate::recovered_view::RecoveredCheckpointView;
use sha2::{Digest, Sha256};
use std::fs::{File, OpenOptions};
use std::io;
use std::ops::ControlFlow;
use std::path::Path;

/// Name of the checkpoint created inside a checkpoint-store compacted copy.
pub const COMPACTED_CHECKPOINT_FILE: &str = "index.checkpoint";

// A private staging lock is explicitly released, including on ordinary error
// paths, so a duplicated descriptor cannot delay publication or cleanup.
struct PrivateLock {
    file: File,
    active: bool,
}

impl PrivateLock {
    fn acquire(directory: &Path) -> io::Result<Self> {
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .open(directory.join("store.lock"))?;
        fs2::FileExt::try_lock_exclusive(&file)?;
        Ok(Self { file, active: true })
    }

    fn release(&mut self) -> io::Result<()> {
        if self.active {
            fs2::FileExt::unlock(&self.file)?;
            self.active = false;
        }
        Ok(())
    }
}

impl Drop for PrivateLock {
    fn drop(&mut self) {
        if self.active {
            let _ = fs2::FileExt::unlock(&self.file);
        }
    }
}

fn hash_entry(hash: &mut Sha256, key: &[u8], value_len: usize, value_digest: [u8; 32]) {
    hash.update((key.len() as u64).to_le_bytes());
    hash.update(key);
    hash.update((value_len as u64).to_le_bytes());
    hash.update(value_digest);
}

#[derive(Default)]
pub(crate) struct CheckpointCopyOptions {
    pub(crate) checkpoint_limits: Option<CheckpointViewLimits>,
    pub(crate) source_value_read_bytes: Option<u64>,
    pub(crate) target_log_bytes: Option<u64>,
    /// Where the copy is staged before publication; the destination's
    /// parent when unset. Economy reclaim stages in its own owned directory.
    pub(crate) stage_parent: Option<std::path::PathBuf>,
    /// Experimental: write the compacted checkpoint as `EMDAIDX2` with small
    /// values inline (economy reclaim).
    pub(crate) inline_values: bool,
}

impl CheckpointCopyOptions {
    pub(crate) fn charge_source_reads(&mut self, bytes: u64) -> io::Result<()> {
        charge(
            &mut self.source_value_read_bytes,
            bytes,
            "checkpoint compaction source log read byte limit exceeded",
        )
    }

    pub(crate) fn charge_target_log(&mut self, bytes: u64) -> io::Result<()> {
        charge(
            &mut self.target_log_bytes,
            bytes,
            "checkpoint compaction target log byte limit exceeded",
        )
    }
}

fn charge(remaining: &mut Option<u64>, bytes: u64, message: &'static str) -> io::Result<()> {
    if let Some(remaining) = remaining {
        *remaining = remaining
            .checked_sub(bytes)
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, message))?;
    }
    Ok(())
}

// Overlap small scattered disk reads during reclaim. Queue only keys and
// locations already charged to both budgets. Advice never supplies bytes:
// GroupedCopy still reads and verifies each value in the original key order.
#[cfg(target_os = "linux")]
#[derive(Default)]
struct ReclaimHints {
    sample: Option<std::time::Instant>,
    previous: Option<u64>,
    samples: usize,
    scattered: usize,
    file: Option<std::sync::Arc<File>>,
    pending: std::collections::VecDeque<(crate::log::LiveKey, crate::log::ValueLocation)>,
}

#[cfg(target_os = "linux")]
impl ReclaimHints {
    fn new(enabled: bool) -> Self {
        Self {
            sample: enabled.then(std::time::Instant::now),
            ..Self::default()
        }
    }

    fn enqueue(
        &mut self,
        log: &Log,
        key: &[u8],
        location: crate::log::ValueLocation,
        write: &mut impl FnMut(&[u8], crate::log::ValueLocation) -> io::Result<()>,
    ) -> io::Result<bool> {
        if let Some(start) = self.sample {
            if self
                .previous
                .replace(location.offset)
                .is_some_and(|offset| offset.abs_diff(location.offset) > 65536)
            {
                self.scattered += 1;
            }
            self.samples += 1;
            if self.samples == 9 {
                self.sample = None;
                if self.scattered >= 6 && start.elapsed().as_micros() >= 200 {
                    self.file = log.scan_file();
                }
            }
        }
        let Some(file) = &self.file else {
            return Ok(false);
        };
        if location.length() > 4096 {
            self.flush(write)?;
            return Ok(false);
        }
        if let Some(len) = std::num::NonZeroU64::new(location.length() as u64) {
            let _ = rustix::fs::fadvise(
                file.as_ref(),
                location.offset,
                Some(len),
                rustix::fs::Advice::WillNeed,
            );
        }
        if self.pending.len() == 32 {
            let (key, loc) = self.pending.pop_front().expect("full queue");
            write(&key, loc)?;
        }
        self.pending.push_back((key.into(), location));
        Ok(true)
    }

    fn flush(
        &mut self,
        write: &mut impl FnMut(&[u8], crate::log::ValueLocation) -> io::Result<()>,
    ) -> io::Result<()> {
        for (key, loc) in self.pending.drain(..) {
            write(&key, loc)?;
        }
        Ok(())
    }
}

// During offline reclaim only, group already admitted small values in log
// order. At most 64 inline keys and one 40 KiB read window. Large values,
// isolated locations and keys needing heap storage retain the direct path.
struct ReclaimBatch<'a> {
    ahead: LogReadAhead<'a>,
    pending: Vec<(LiveKey, ValueLocation)>,
    singles: usize,
}

impl<'a> ReclaimBatch<'a> {
    fn new(source: &'a Log) -> Self {
        Self {
            // 64 values of up to 512 bytes and at most 63 gaps of 128.
            ahead: LogReadAhead::with_buf(source, Vec::with_capacity(64 * (512 + 128))),
            pending: Vec::new(),
            singles: 0,
        }
    }

    fn push(
        &mut self,
        key: &[u8],
        loc: ValueLocation,
        emit: &mut impl FnMut(&[u8], ValueLocation, Option<&[u8]>) -> io::Result<()>,
    ) -> io::Result<()> {
        // A scattered log pays for one direct read per value either way.
        // Stop copying keys after 16 consecutive unsuccessful groups.
        if self.singles >= 16 {
            return emit(key, loc, None);
        }
        let Some(short) = LiveKey::inline(key).filter(|_| (1..=512).contains(&loc.length())) else {
            self.flush(emit)?;
            return emit(key, loc, None);
        };
        // Do not pull sparse or out-of-order log pages into the window.
        if self.pending.len() == 64
            || self.pending.last().is_some_and(|(_, prev)| {
                let end = prev.offset.saturating_add(prev.length() as u64);
                loc.offset < end || loc.offset - end > 128
            })
        {
            self.flush(emit)?;
            if self.singles >= 16 {
                return emit(key, loc, None);
            }
        }
        self.pending.push((short, loc));
        Ok(())
    }

    fn flush(
        &mut self,
        emit: &mut impl FnMut(&[u8], ValueLocation, Option<&[u8]>) -> io::Result<()>,
    ) -> io::Result<()> {
        if self.pending.len() == 1 {
            self.singles += 1;
            let (key, loc) = self.pending.pop().unwrap();
            return emit(&key, loc, None);
        }
        self.singles = 0;
        for (i, (key, loc)) in self.pending.iter().enumerate() {
            // The window is speculative. Check each value against its
            // original index CRC before emitting it in key order.
            let bytes = self.ahead.read_slice_with_peek(*loc, |push| {
                for (_, next) in &self.pending[i + 1..] {
                    if !push(*next) {
                        break;
                    }
                }
            })?;
            emit(key, *loc, Some(&bytes))?;
        }
        self.pending.clear();
        Ok(())
    }
}

fn copy_live(
    source: &Log,
    view: &RecoveredCheckpointView,
    target: &Log,
    options: &mut CheckpointCopyOptions,
    reads: &mut crate::store::source_read_budget::SourceReadBudget,
) -> io::Result<(u64, [u8; 32])> {
    let mut copy = GroupedCopy::new(target, None)?;
    let mut count = 0_u64;
    let mut hash = Sha256::new();
    // Only the offline economy exchange owns a stage parent. Other copy
    // paths retain their existing synchronous read and error ordering.
    #[cfg(target_os = "linux")]
    let mut hints = ReclaimHints::new(options.stage_parent.is_some());
    let mut batch = options
        .stage_parent
        .as_ref()
        .map(|_| ReclaimBatch::new(source));
    let mut emit =
        |key: &[u8], location: ValueLocation, verified: Option<&[u8]>| -> io::Result<()> {
            let mut value = Sha256::new();
            if let Some(bytes) = verified {
                copy.put(key, location.length(), |dst| {
                    dst.copy_from_slice(bytes);
                    value.update(dst);
                    Ok(())
                })?;
            } else {
                copy.put_log_value(key, source, location, |chunk| value.update(chunk))?;
            }
            hash_entry(&mut hash, key, location.length(), value.finalize().into());
            count = count
                .checked_add(1)
                .ok_or_else(|| io::Error::other("compacted key count overflow"))?;
            Ok(())
        };
    let mut write = |key: &[u8], location: ValueLocation| match &mut batch {
        Some(batch) => batch.push(key, location, &mut emit),
        None => emit(key, location, None),
    };
    view.visit_entries(None, None, |key, location| {
        options.charge_source_reads(location.length() as u64)?;
        reads.charge(location.length() as u64)?;
        options.charge_target_log(
            (record::HEADER_SIZE + key.len() + location.length() + record::CHECKSUM_SIZE) as u64,
        )?;
        #[cfg(target_os = "linux")]
        if hints.enqueue(source, key, location, &mut write)? {
            return Ok(ControlFlow::Continue(()));
        }
        write(key, location)?;
        Ok(ControlFlow::Continue(()))
    })?;
    #[cfg(target_os = "linux")]
    hints.flush(&mut write)?;
    if let Some(batch) = &mut batch {
        batch.flush(&mut emit)?;
    }
    copy.finish()?;
    Ok((count, hash.finalize().into()))
}

pub(crate) fn compact_checkpoint(
    source: &Log,
    view: &RecoveredCheckpointView,
    count: u64,
    target: (&Path, CheckpointCopyOptions),
) -> io::Result<[u8; 32]> {
    compact_checkpoint_with_hooks(
        source,
        view,
        count,
        target,
        crate::directory::sync_existing,
        || Ok(()),
        |_| Ok(()),
    )
}

pub(crate) fn compact_checkpoint_with_hooks(
    source: &Log,
    view: &RecoveredCheckpointView,
    expected_count: u64,
    target_path: (&Path, CheckpointCopyOptions),
    sync_parent: impl FnOnce(&Path) -> io::Result<()>,
    before_publish: impl FnOnce() -> io::Result<()>,
    after_copy: impl FnOnce(&Path) -> io::Result<()>,
) -> io::Result<[u8; 32]> {
    compact_checkpoint_copy(
        source,
        view,
        expected_count,
        target_path,
        (sync_parent, before_publish, after_copy),
        true,
        &mut crate::store::source_read_budget::SourceReadBudget(None),
    )
}

/// Copies a captured view while the source may still accept commits. A
/// concurrent commit can advance the source witness, so the caller must
/// verify it later while excluding writers. `reads` is charged each live
/// value's length before that value is read.
pub(crate) fn compact_checkpoint_concurrent(
    source: &Log,
    view: &RecoveredCheckpointView,
    expected_count: u64,
    target_path: (&Path, CheckpointCopyOptions),
    before_publish: impl FnOnce() -> io::Result<()>,
    reads: &mut crate::store::source_read_budget::SourceReadBudget,
) -> io::Result<[u8; 32]> {
    compact_checkpoint_copy(
        source,
        view,
        expected_count,
        target_path,
        (
            crate::directory::sync_existing,
            before_publish,
            |_: &Path| Ok(()),
        ),
        false,
        reads,
    )
}

fn compact_checkpoint_copy(
    source: &Log,
    view: &RecoveredCheckpointView,
    expected_count: u64,
    target_path: (&Path, CheckpointCopyOptions),
    (sync_parent, before_publish, after_copy): (
        impl FnOnce(&Path) -> io::Result<()>,
        impl FnOnce() -> io::Result<()>,
        impl FnOnce(&Path) -> io::Result<()>,
    ),
    verify_source_witness: bool,
    reads: &mut crate::store::source_read_budget::SourceReadBudget,
) -> io::Result<[u8; 32]> {
    let (destination, mut options) = target_path;
    let destination_parent = backup::parent_directory(destination)?;
    let stage_parent = options.stage_parent.clone();
    let parent = stage_parent.as_deref().unwrap_or(destination_parent);
    let mut staging = crate::staging::Stage::directory(parent)?;
    let target = Store::open(staging.path())?;
    let copied = copy_live(source, view, &target.log, &mut options, reads);
    let closed = target.close_private_store();
    let (copied_count, source_digest) = copied?;
    closed?;
    if copied_count != expected_count {
        return Err(record::invalid_data("compacted source key count mismatch"));
    }
    after_copy(staging.path())?;

    let mut lock = PrivateLock::acquire(staging.path())?;
    let (target, boundary) = Log::open_checkpoint_view(staging.path())?;
    let mut previous = Vec::new();
    let mut target_count = 0_u64;
    let mut target_hash = Sha256::new();
    let mut log_hasher = Sha256::new();
    target.verify_private_puts(boundary, Some(&mut log_hasher), |key, len, digest| {
        if !previous.is_empty() && previous.as_slice() >= key {
            return Err(record::invalid_data(
                "compacted keys are not strictly ordered",
            ));
        }
        hash_entry(&mut target_hash, key, len, digest);
        target_count = target_count
            .checked_add(1)
            .ok_or_else(|| io::Error::other("compacted key count overflow"))?;
        key.clone_into(&mut previous);
        Ok(())
    })?;
    let target_digest: [u8; 32] = target_hash.finalize().into();
    if target_count != expected_count || target_digest != source_digest {
        return Err(record::invalid_data("compacted data verification mismatch"));
    }
    let peak = usize::try_from(target_count)
        .map_err(|_| io::Error::other("compacted key count overflow"))?;
    let digest = crate::checkpoint::create_streaming_in_private_stage(
        &target,
        target_count,
        peak,
        staging.path(),
        crate::checkpoint::StreamingOptions {
            verified_log: crate::checkpoint::VerifiedLog::from_replay(boundary, log_hasher),
            limits: options.checkpoint_limits,
            tracker: None,
            pending_tail: None,
            inline_values: options.inline_values,
        },
        |emit| {
            target.visit_records(0, Some(boundary), |key, location| {
                let location = location
                    .ok_or_else(|| record::invalid_data("compacted log contains a deletion"))?;
                emit(&key, location)
            })
        },
    )?;
    target.verify_witness()?;
    if verify_source_witness {
        source.verify_witness()?;
    }
    drop(target);
    lock.release()?;
    File::open(staging.path())?.sync_all()?;
    before_publish()?;
    staging.publish(destination)?;
    if parent != destination_parent {
        crate::directory::sync_existing(parent)?;
    }
    sync_parent(destination_parent).map_err(|error| {
        io::Error::new(
            error.kind(),
            format!("compacted store may exist but directory synchronization failed: {error}"),
        )
    })?;
    staging.publication_synchronized();
    Ok(digest)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reclaim_batch_preserves_order_and_checks_the_last_buffered_crc() {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::open(dir.path()).unwrap();
        for n in 0..75_u8 {
            let len = match n {
                65 => 0,
                68 => 513,
                _ => 512,
            };
            store
                .put(&vec![n; if n == 71 { 23 } else { 22 }], &vec![n; len])
                .unwrap();
        }
        drop(store);
        let (log, index) = Log::open(dir.path(), false).unwrap();
        let mut batch = ReclaimBatch::new(&log);
        let mut seen = 0_u8;
        let mut emit = |key: &[u8], loc: ValueLocation, verified: Option<&[u8]>| {
            assert_eq!(key[0], seen);
            assert_eq!(verified.is_some(), !matches!(seen, 64 | 65 | 68 | 71));
            if let Some(bytes) = verified {
                assert_eq!(bytes, log.read(loc)?);
            }
            seen += 1;
            Ok(())
        };
        for (key, &location) in &index {
            batch.push(key, location, &mut emit).unwrap();
            assert!(batch.pending.len() <= 64);
        }
        batch.flush(&mut emit).unwrap();
        assert_eq!(seen, 75);
        assert_eq!(batch.ahead.into_buf().capacity(), 64 * (512 + 128));

        let mut batch = ReclaimBatch::new(&log);
        let mut count = 0;
        let mut verify = |_: &[u8], _: ValueLocation, value: Option<&[u8]>| {
            assert!(value.is_some());
            count += 1;
            Ok(())
        };
        for (n, (key, &location)) in index.iter().take(64).enumerate() {
            let mut bad = location;
            if n == 63 {
                bad.checksum ^= 1;
            }
            batch.push(key, bad, &mut verify).unwrap();
        }
        assert_eq!(
            batch.flush(&mut verify).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
        assert_eq!(count, 63);
    }

    #[test]
    fn scattered_reclaim_stops_queueing_without_skipping_entries() {
        let dir = tempfile::tempdir().unwrap();
        let (log, _) = Log::open(dir.path(), true).unwrap();
        let mut batch = ReclaimBatch::new(&log);
        let mut seen = 0;
        let mut direct = |key: &[u8], _: ValueLocation, value: Option<&[u8]>| {
            assert!(value.is_none());
            assert_eq!(key, &[seen]);
            seen += 1;
            Ok(())
        };
        for i in 0..32_u8 {
            // 129-byte gaps followed by nearby values after fallback.
            let offset = if i < 17 {
                u64::from(i) * 130
            } else {
                2080 + u64::from(i - 16)
            };
            batch
                .push(&[i], ValueLocation::new(offset, 1, 0), &mut direct)
                .unwrap();
        }
        assert!(batch.pending.is_empty());
        batch.flush(&mut direct).unwrap();
        assert_eq!(seen, 32);
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn reclaim_hints_keep_copy_order_across_windows_and_large_values() {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::open(dir.path()).unwrap();
        for n in 0..72_u8 {
            let size = match n {
                3 => 0,
                40 => 4097,
                _ => 64,
            };
            store.put(&[n; 32], &vec![n; size]).unwrap();
        }
        drop(store);
        let (log, index) = Log::open(dir.path(), false).unwrap();
        let mut hints = ReclaimHints {
            file: Some(std::sync::Arc::new(
                File::open(dir.path().join("records.log")).unwrap(),
            )),
            ..Default::default()
        };
        let mut seen = 0_u8;
        let mut write = |key: &[u8], loc| {
            assert_eq!(key, &[seen; 32]);
            let data = log.read(loc)?;
            assert!(data.iter().all(|byte| *byte == seen));
            seen += 1;
            Ok(())
        };
        for (key, &loc) in &index {
            if !hints.enqueue(&log, key, loc, &mut write).unwrap() {
                assert_eq!(loc.length(), 4097);
                write(key, loc).unwrap();
            }
            assert!(hints.pending.len() <= 32);
        }
        hints.flush(&mut write).unwrap();
        assert_eq!(seen, 72);
        let (key, &loc) = index.iter().next().unwrap();
        let mut corrupt = loc;
        corrupt.checksum ^= 1;
        let mut verify = |_: &[u8], location| log.read(location).map(drop);
        assert!(hints.enqueue(&log, key, corrupt, &mut verify).unwrap());
        assert_eq!(
            hints.flush(&mut verify).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
    }

    #[test]
    fn private_verification_lock_releases_even_with_duplicate_descriptors() {
        let directory = tempfile::tempdir().unwrap();
        Store::open(directory.path())
            .unwrap()
            .close_private_store()
            .unwrap();
        let mut lock = PrivateLock::acquire(directory.path()).unwrap();
        let duplicate = lock.file.try_clone().unwrap();
        assert!(Store::open(directory.path()).is_err());
        lock.release().unwrap();
        let reopened = Store::open(directory.path()).unwrap();
        drop(duplicate);
        reopened.close_private_store().unwrap();

        let lock = PrivateLock::acquire(directory.path()).unwrap();
        let duplicate = lock.file.try_clone().unwrap();
        drop(lock);
        let reopened = Store::open(directory.path()).unwrap();
        drop(duplicate);
        reopened.close_private_store().unwrap();
    }
}
