//! Append, durability, read verification, and recovery for the record log.

#[cfg(target_os = "linux")]
mod preallocated;

#[cfg(feature = "server")]
mod scrub;
#[cfg(feature = "server")]
pub use scrub::verify_plain_log;

use crate::checkpoint;
use crate::log_io::LogIo;
use crate::metadata_witness;
use crate::record::batch::stream::{StreamValue, ValueHash};
use crate::record::{self, HEADER_SIZE, Header, Operation, crc32_ieee};
use crate::recovery::RecoveryReader;
use crate::witness::{self, LOG_HEADER_SIZE, LogId, Witness};
use sha2::Sha256;
use std::borrow::Cow;
use std::collections::BTreeMap;
use std::fs::{File, OpenOptions};
use std::io::{self, IoSlice, Write};
use std::os::unix::fs::MetadataExt;
use std::path::Path;
use std::sync::Arc;

const PREALLOCATED_RECORDS: &str = "records.preallocated";
const PREALLOCATED_BOUNDARY: &str = "commit.boundary";

fn entry_exists(path: &Path) -> io::Result<bool> {
    match std::fs::symlink_metadata(path) {
        Ok(_) => Ok(true),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error),
    }
}

fn reject_preallocated_files(directory: &Path) -> io::Result<()> {
    for name in [PREALLOCATED_RECORDS, PREALLOCATED_BOUNDARY] {
        if entry_exists(&directory.join(name))? {
            return Err(io::Error::new(
                io::ErrorKind::Unsupported,
                "preallocated store requires the preallocated log open method",
            ));
        }
    }
    Ok(())
}

pub(crate) const INLINE_VALUE_COMPARE_BYTES: usize = 256;
pub(crate) const SCAN_READ_AHEAD_BYTES: usize = 64 * 1024;
pub(crate) const SCAN_READ_AHEAD_MAX_GAP: u64 = 4 * 1024;
const SCAN_READ_AHEAD_MAX_SKIPPED: usize = 8;
pub(crate) const SCAN_READ_AHEAD_MAX_PEEK: usize = 512;

#[cfg(target_os = "linux")]
type SmallRead = (u64, u64, usize, ValueLocation);

#[cfg(target_os = "linux")]
struct BulkReadHints {
    repeated: bool,
    started: Option<std::time::Instant>,
    next: usize,
}

#[cfg(target_os = "linux")]
impl BulkReadHints {
    // Repeated locations share a read. Sample four different offsets so
    // a repeated first key cannot hide an otherwise scattered batch.
    fn scattered(entries: &[SmallRead]) -> bool {
        let first = entries[0].0;
        let mut last = first;
        let mut distinct = 1;
        for &(offset, ..) in &entries[1..] {
            if offset != last {
                distinct += 1;
                if distinct == 4 {
                    return offset - first > SCAN_READ_AHEAD_BYTES as u64;
                }
                last = offset;
            }
        }
        false
    }

    fn new(enabled: bool, entries: &[SmallRead]) -> Self {
        let eligible = enabled && entries.len() >= 16;
        // Only widen the sample when all four sorted slots refer to
        // one offset. Keep the existing policy for mixed prefixes.
        let repeated = eligible && entries[0].0 == entries[3].0;
        let scattered = eligible
            && (entries[3].0 - entries[0].0 > SCAN_READ_AHEAD_BYTES as u64
                || (repeated && Self::scattered(entries)));
        Self {
            repeated,
            started: scattered.then(std::time::Instant::now),
            next: 4,
        }
    }

    fn window_end(entries: &[SmallRead], index: usize) -> usize {
        let mut distinct = 0;
        for i in index..entries.len() {
            if i == index || entries[i - 1].0 != entries[i].0 {
                if distinct == 24 {
                    return i;
                }
                distinct += 1;
            }
        }
        entries.len()
    }

    fn issue(&mut self, log: &Log, entries: &[SmallRead], index: usize) {
        if index < self.next {
            return;
        }
        let Some(started) = self.started else { return };
        if self.next == 4 && started.elapsed().as_micros() < 100 {
            self.started = None;
            return;
        }
        let Some(file) = log.scan_file() else {
            self.started = None;
            return;
        };
        // Entries are sorted, nonempty and already admitted. Never pass
        // zero to fadvise (it would mean the entire remaining file).
        // Preserve the original contiguous hint loop unless the sample
        // showed duplicates. Count distinct offsets only on that path.
        let advise = |&(offset, end, _, _): &SmallRead| {
            if (1..=4096).contains(&(end - offset)) {
                let _ = rustix::fs::fadvise(
                    file.as_ref(),
                    offset,
                    std::num::NonZeroU64::new(end - offset),
                    rustix::fs::Advice::WillNeed,
                );
            }
        };
        if self.repeated {
            self.next = Self::window_end(entries, index);
            let mut previous = None;
            for entry in &entries[index..self.next] {
                if previous != Some(entry.0) {
                    advise(entry);
                    previous = Some(entry.0);
                }
            }
        } else {
            self.next = (index + 24).min(entries.len());
            entries[index..self.next].iter().for_each(advise);
        }
    }
}

pub(crate) type LocationPeek<'a> = &'a mut dyn FnMut(&mut dyn FnMut(ValueLocation) -> bool);

/// Bounded, ephemeral read-ahead buffer for sequential and batched log reads.
///
/// Coalesces nearby `pread` calls into a single read of at most 64 KiB spanning
/// only live locations from the current scan or batch. Every returned value is
/// still CRC-32 verified against its own `ValueLocation::checksum`.
pub(crate) struct LogReadAhead<'a> {
    log: &'a Log,
    buf: Vec<u8>,
    start: u64,
    end: u64,
}

impl<'a> LogReadAhead<'a> {
    pub(crate) fn new(log: &'a Log) -> Self {
        Self::with_buf(log, Vec::new())
    }

    pub(crate) fn with_buf(log: &'a Log, buf: Vec<u8>) -> Self {
        Self {
            log,
            buf,
            start: 0,
            end: 0,
        }
    }

    pub(crate) fn into_buf(self) -> Vec<u8> {
        self.buf
    }

    pub(crate) fn read_with_peek(
        &mut self,
        location: ValueLocation,
        peek_next: impl FnOnce(&mut dyn FnMut(ValueLocation) -> bool),
    ) -> io::Result<Vec<u8>> {
        self.read_slice_with_peek(location, peek_next)
            .map(std::borrow::Cow::into_owned)
    }

    /// As `read_with_peek`, but borrows the verified value from the
    /// read-ahead window instead of copying it when it lies there.
    pub(crate) fn read_slice_with_peek(
        &mut self,
        location: ValueLocation,
        peek_next: impl FnOnce(&mut dyn FnMut(ValueLocation) -> bool),
    ) -> io::Result<std::borrow::Cow<'_, [u8]>> {
        use std::borrow::Cow;
        if location.length() == 0 || location.length() > SCAN_READ_AHEAD_BYTES {
            return self.log.read(location).map(Cow::Owned);
        }
        let loc_end = location
            .offset
            .checked_add(location.length() as u64)
            .ok_or_else(|| record::invalid_data("stored value offset overflow"))?;
        if self.start < self.end && location.offset >= self.start && loc_end <= self.end {
            return self.slice_verified(location, loc_end).map(Cow::Borrowed);
        }
        let active_start = self.start;
        let active_end = self.end;
        let mut span_start = location.offset;
        let mut span_end = loc_end;
        let mut count = 1_usize;
        let mut skipped = 0_usize;
        let mut peeked = 0_usize;
        peek_next(&mut |next| {
            peeked += 1;
            if peeked > SCAN_READ_AHEAD_MAX_PEEK {
                return false;
            }
            if next.length() == 0 || next.length() > SCAN_READ_AHEAD_BYTES {
                skipped += 1;
                return skipped <= SCAN_READ_AHEAD_MAX_SKIPPED;
            }
            let Some(next_end) = next.offset.checked_add(next.length() as u64) else {
                return false;
            };
            // If an upcoming entry is already inside our active window, keep
            // the window intact and read this outlier directly.
            if active_start < active_end && next.offset >= active_start && next_end <= active_end {
                return false;
            }
            let gap = if next.offset >= span_end {
                next.offset - span_end
            } else {
                span_start.saturating_sub(next_end)
            };
            if gap > SCAN_READ_AHEAD_MAX_GAP {
                skipped += 1;
                return skipped <= SCAN_READ_AHEAD_MAX_SKIPPED;
            }
            let new_start = span_start.min(next.offset);
            let new_end = span_end.max(next_end);
            if new_end.saturating_sub(new_start) > SCAN_READ_AHEAD_BYTES as u64 {
                return false;
            }
            span_start = new_start;
            span_end = new_end;
            count += 1;
            true
        });
        if count < 2 {
            // An isolated outlier reads directly without evicting a live
            // sequential read-ahead window.
            return self.log.read(location).map(Cow::Owned);
        }
        let span_len = (span_end - span_start) as usize;
        // Clear valid bounds before resizing/reading so an I/O error never
        // leaves partial or stale bytes visible as a valid window.
        self.start = 0;
        self.end = 0;
        if self.buf.len() < span_len {
            self.buf.resize(span_len, 0);
        }
        if let Err(error) = self
            .log
            .file
            .read_exact_at(&mut self.buf[..span_len], span_start)
        {
            // Only fall back to an exact read of `location` when the file was
            // truncated inside the speculatively peeked tail beyond `loc_end`.
            // Real I/O errors and short reads covering `location` propagate.
            if error.kind() == io::ErrorKind::UnexpectedEof
                && self
                    .log
                    .file
                    .len()
                    .is_ok_and(|len| loc_end <= len && span_end > len)
            {
                return self.log.read(location).map(Cow::Owned);
            }
            return Err(error);
        }
        self.start = span_start;
        self.end = span_end;
        self.slice_verified(location, loc_end).map(Cow::Borrowed)
    }

    fn slice_verified(&self, location: ValueLocation, loc_end: u64) -> io::Result<&[u8]> {
        let from = (location.offset - self.start) as usize;
        let to = (loc_end - self.start) as usize;
        let bytes = &self.buf[from..to];
        if crc32_ieee(bytes) != location.checksum {
            return Err(record::invalid_data("stored value checksum mismatch"));
        }
        Ok(bytes)
    }
}

/// Optional logical limits for a full-log ordinary store open.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct StoreRecoveryLimits {
    /// Total encoded log bytes, including superseded records and tombstones.
    pub max_log_bytes: Option<u64>,
    /// Simultaneously live keys at any replayed point.
    pub max_live_keys: Option<usize>,
    /// Combined bytes of simultaneously live keys at any replayed point.
    pub max_live_key_bytes: Option<usize>,
    /// Mutations admitted during recovery, including each ordered batch child.
    pub max_recovery_operations: Option<u64>,
}

/// Admission caps for the extra index built by full historical verification.
/// Log bytes also bound the encoded input, including atomic batch records;
/// neither cap is a total process-memory or recovery bound.
#[derive(Clone, Copy)]
pub struct PeakVerificationLimits {
    /// Maximum encoded historical log length.
    pub max_log_bytes: u64,
    /// Maximum simultaneous live keys during replay.
    pub max_live_keys: usize,
    /// Maximum sum of live key lengths during replay.
    pub max_live_key_bytes: usize,
}

fn verified_key_bytes(current: usize, added: usize, bounded: bool) -> io::Result<usize> {
    current.checked_add(added).ok_or_else(|| {
        if bounded {
            io::Error::new(
                io::ErrorKind::InvalidInput,
                "verification live key limit exceeded",
            )
        } else {
            record::invalid_data("replayed live key bytes overflow")
        }
    })
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) struct GenerationId(pub(crate) LogId);

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) struct GenerationLocation {
    pub(crate) generation: Option<GenerationId>,
    pub(crate) location: ValueLocation,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) struct ValueLocation {
    pub(crate) offset: u64,
    pub(crate) checksum: u32,
    size_plus_one: std::num::NonZeroU32,
}

const _: () = assert!(std::mem::size_of::<ValueLocation>() == 16);
const _: () = assert!(std::mem::size_of::<Option<ValueLocation>>() == 16);

impl ValueLocation {
    pub(crate) fn new(offset: u64, length: usize, checksum: u32) -> Self {
        assert!(
            length <= record::MAX_VALUE,
            "value location length was validated"
        );
        Self {
            offset,
            checksum,
            // Keep zero available for an absent location in the index.
            size_plus_one: std::num::NonZeroU32::new(length as u32 + 1).unwrap(),
        }
    }

    pub(crate) fn length(self) -> usize {
        (self.size_plus_one.get() - 1) as usize
    }
}

mod live_key;
pub(crate) use live_key::LiveKey;
pub(crate) type LiveIndex = BTreeMap<LiveKey, ValueLocation>;

pub(crate) struct BatchUpdate {
    pub(crate) key: Vec<u8>,
    pub(crate) location: Option<ValueLocation>,
}

/// Construct the replay result independently for decoder and encoder checks.
#[cfg(test)]
pub(crate) fn prepare_batch(payload: &[u8], outer: ValueLocation) -> io::Result<Vec<BatchUpdate>> {
    if payload.len() != outer.length() {
        return Err(record::invalid_data("batch value length mismatch"));
    }
    let mut updates = Vec::with_capacity(record::batch::payload_count(payload)?);
    record::batch::visit_payload(payload, |entry| {
        let location = match entry.operation {
            Operation::Put => Some(ValueLocation::new(
                outer
                    .offset
                    .checked_add(entry.value_offset as u64)
                    .ok_or_else(|| record::invalid_data("batch value offset overflow"))?,
                entry.value_len,
                entry.checksum,
            )),
            Operation::Delete => None,
            Operation::Batch => return Err(record::invalid_data("nested batch")),
        };
        updates.push(BatchUpdate {
            key: entry.key.to_vec(),
            location,
        });
        Ok(())
    })?;
    Ok(updates)
}

pub(crate) struct AppendRecord<'a> {
    pub(crate) encoded: &'a [u8],
    pub(crate) key_len: usize,
    pub(crate) value_len: usize,
    pub(crate) checksum: u32,
}

struct ReplayedEnd {
    length: u64,
    adoption: Option<checkpoint::VerifiedLog>,
}

pub(crate) enum CheckpointSource<'a> {
    Plain(&'a Path, &'a [u8; 32]),
    #[cfg(feature = "encrypted-backup")]
    Encrypted(&'a Path, &'a [u8; 32], &'a [u8; 32]),
}

pub(crate) struct Log {
    file: Box<dyn LogIo>,
    log_id: Option<LogId>,
    witness: Option<Witness>,
    metadata: bool,
    anchor: Option<Witness>,
    // True only for V2 stores (external witness) when the log volume supports
    // barrier-ordered sync (`F_BARRIERFSYNC` on macOS APFS/HFS+) and the log
    // and witness reside on the same device. Never true for legacy or V3 logs.
    ordered_barrier_sync: bool,
}

fn compute_ordered_barrier_sync(
    file: &dyn LogIo,
    metadata: bool,
    witness: Option<&Witness>,
) -> bool {
    if metadata {
        return false;
    }
    let Some(witness) = witness else {
        return false;
    };
    let Ok(true) = file.supports_ordered_witness_barrier() else {
        return false;
    };
    match (file.file_identity(), witness.device_id()) {
        (Ok(Some((log_dev, _))), Ok(Some(witness_dev))) => log_dev == witness_dev,
        _ => false,
    }
}

/// Appends to an exclusively owned staging log. The stage must be discarded
/// on error and fully verified after synchronization, before publication.
pub(crate) struct PrivateCopyLog<'a> {
    log: &'a Log,
    initial: u64,
    end: u64,
}

impl PrivateCopyLog<'_> {
    fn check_end(&self) -> io::Result<()> {
        if self.log.len()? != self.end {
            return Err(record::invalid_data("private copy log length changed"));
        }
        Ok(())
    }

    pub(crate) fn append_group(&mut self, records: &[Vec<u8>]) -> io::Result<()> {
        if records.is_empty() {
            return Ok(());
        }
        self.check_end()?;
        let mut end = self.end;
        let mut buffers = Vec::with_capacity(records.len());
        for record in records {
            end = end
                .checked_add(record.len() as u64)
                .ok_or_else(offset_overflow)?;
            buffers.push(IoSlice::new(record));
        }
        self.log.file.append_vectored(&mut buffers)?;
        self.end = end;
        Ok(())
    }

    /// Stream and checksum an ordinary record. The producer must authenticate
    /// the entire value and propagate append errors before returning success.
    pub(crate) fn append_put(
        &mut self,
        key: &[u8],
        value_len: usize,
        produce: impl FnOnce(&mut dyn FnMut(&[u8]) -> io::Result<()>) -> io::Result<()>,
    ) -> io::Result<()> {
        let header = record::encode_header(Operation::Put, key, value_len)?;
        self.check_end()?;
        let size = HEADER_SIZE + key.len() + value_len + record::CHECKSUM_SIZE;
        let end = self
            .end
            .checked_add(size as u64)
            .ok_or_else(offset_overflow)?;
        let mut checksum = crc32fast::Hasher::new();
        checksum.update(&header);
        checksum.update(key);
        self.log
            .file
            .append_vectored(&mut [IoSlice::new(&header), IoSlice::new(key)])?;
        let mut remaining = value_len;
        produce(&mut |bytes| {
            remaining = remaining
                .checked_sub(bytes.len())
                .ok_or_else(|| record::invalid_data("stream exceeded declared value length"))?;
            checksum.update(bytes);
            self.log.file.append_all(bytes)
        })?;
        if remaining != 0 {
            return Err(record::invalid_data(
                "stream ended before declared value length",
            ));
        }
        self.log
            .file
            .append_all(&checksum.finalize().to_le_bytes())?;
        self.end = end;
        Ok(())
    }

    pub(crate) fn finish(self) -> io::Result<()> {
        self.check_end()?;
        if self.end == self.initial {
            return Ok(());
        }
        self.log.verify_witness_at(self.initial)?;
        self.log.sync_validated_boundary(self.end)
    }
}

fn offset_overflow() -> io::Error {
    io::Error::other("log offset overflow")
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum InitializationPoint {
    LogCreated,
    MetadataDecided,
    HeaderWritten,
    LogSynced,
    WitnessFileCreated,
    WitnessWritten,
    WitnessSynced,
    WitnessDirectorySynced,
    WitnessCreated,
    StoreDirectorySynced,
}

impl Log {
    #[cfg(feature = "encrypted-backup")]
    pub(crate) fn open_encrypted(
        path: &Path,
        may_initialize: bool,
        limits: StoreRecoveryLimits,
        master: &[u8; 32],
        checkpoint: Option<CheckpointSource<'_>>,
    ) -> io::Result<(Self, LiveIndex)> {
        use crate::encrypted_log_io::{EncryptedLogIo, EncryptedMarker};
        use crate::witness::WitnessIo;

        reject_preallocated_files(path)?;
        let log_path = path.join("records.log");
        let create = if may_initialize && !witness::exists(path)? {
            match std::fs::symlink_metadata(&log_path) {
                Ok(_) => false,
                Err(error) if error.kind() == io::ErrorKind::NotFound => true,
                Err(error) => return Err(error),
            }
        } else {
            false
        };
        let (file, marker_key) =
            EncryptedLogIo::open(&log_path, create, master, limits.max_log_bytes)?;
        let mut header = [0; LOG_HEADER_SIZE];
        if create {
            header = witness::new_header()?;
            file.append_all(&header)?;
            file.sync_data()?;
        } else {
            file.read_exact_at(&mut header, 0)?;
        }
        let id = witness::parse_header(&header)?;
        let marker = EncryptedMarker::open(&path.join("commit.state"), marker_key, create)?;
        if create {
            marker.write_all_at(&witness::encode(&id, LOG_HEADER_SIZE as u64), 0)?;
            marker.sync_data()?;
        }
        File::open(path)?.sync_all()?;
        let (witness, boundary) = Witness::from_io(Box::new(marker), id)?;
        let (log, index, validated_end) = Self::from_parts(
            Box::new(file),
            Some(id),
            Some(witness),
            Some(boundary),
            false,
            (limits, None),
            checkpoint,
        )?;
        log.adopt_replayed_tail(Some(boundary), validated_end, || Ok(()), None)?;
        Ok((log, index))
    }

    #[cfg(feature = "encrypted-backup")]
    pub(crate) fn write_encrypted_restore(
        path: &Path,
        source: &Self,
        source_len: u64,
        source_digest: &[u8; 32],
        master: &[u8; 32],
    ) -> io::Result<()> {
        use crate::encrypted_log_io::{EncryptedLogIo, EncryptedMarker};
        use crate::witness::WitnessIo;
        use sha2::Digest;
        use zeroize::Zeroizing;

        let (file, marker_key) =
            EncryptedLogIo::open(&path.join("records.log"), true, master, None)?;
        let header = witness::new_header()?;
        let id = witness::parse_header(&header)?;
        file.append_all(&header)?;
        let mut offset = 0;
        let mut digest = Sha256::new();
        let mut target_digest = Sha256::new();
        target_digest.update(header);
        let mut buffer = Zeroizing::new(vec![0_u8; 64 * 1024]);
        let skip = if source.id().is_some() {
            LOG_HEADER_SIZE
        } else {
            0
        };
        if skip > 0 {
            source.read_bytes(&mut buffer[..skip], 0)?;
            digest.update(&buffer[..skip]);
            offset = skip as u64;
        }
        while offset < source_len {
            let count = (source_len - offset).min(buffer.len() as u64) as usize;
            source.read_bytes(&mut buffer[..count], offset)?;
            digest.update(&buffer[..count]);
            target_digest.update(&buffer[..count]);
            file.append_all(&buffer[..count])?;
            offset += count as u64;
        }
        if &<[u8; 32]>::from(digest.finalize()) != source_digest {
            return Err(record::invalid_data(
                "source backup changed during encrypted restore",
            ));
        }
        file.sync_data()?;
        let end = file.len()?;
        Self::verify_io_digest(Box::new(file), end, &target_digest.finalize().into())?;
        let marker = EncryptedMarker::open(&path.join("commit.state"), marker_key, true)?;
        marker.write_all_at(&witness::encode(&id, end), 0)?;
        marker.sync_data()?;
        let (_, observed) = Witness::from_io(Box::new(marker), id)?;
        if observed != end {
            return Err(record::invalid_data("encrypted restore witness changed"));
        }
        File::open(path)?.sync_all()
    }

    pub(crate) fn require_plaintext_source(&self) -> io::Result<()> {
        if self.file.is_encrypted() {
            return Err(io::Error::new(
                io::ErrorKind::Unsupported,
                "use encrypted backup for this native encrypted store",
            ));
        }
        Ok(())
    }

    /// Reopen an already validated, locked witnessed log for appends without
    /// building a second in-memory index. The caller must validate the whole
    /// suffix and synchronize any complete unacknowledged tail before use.
    pub(crate) fn open_checkpoint_writer(
        path: &Path,
        expected: u64,
        expected_len: u64,
    ) -> io::Result<Self> {
        let file = OpenOptions::new()
            .read(true)
            .append(true)
            .open(path.join("records.log"))?;
        let (id, metadata) = log_identity(&file)?;
        let id = id.ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::Unsupported,
                "checkpoint writer requires a witnessed store",
            )
        })?;
        if !metadata && metadata_witness::is_present(&file)? {
            return Err(record::invalid_data(
                "metadata witness exists without its V3 log header",
            ));
        }
        let (file, anchor, witness, boundary): (Box<dyn LogIo>, _, _, _) = if metadata {
            let (anchor, initial) = Witness::open(path, id)?;
            if initial != LOG_HEADER_SIZE as u64 {
                return Err(record::invalid_data("invalid metadata log identity anchor"));
            }
            let file = Arc::new(file);
            let (witness, boundary) = metadata_witness::open_shared(Arc::clone(&file), id)?;
            (Box::new(file), Some(anchor), witness, boundary)
        } else {
            let (witness, boundary) = Witness::open(path, id)?;
            (Box::new(file), None, witness, boundary)
        };
        if boundary != expected || expected_len < boundary || file.len()? != expected_len {
            return Err(record::invalid_data(
                "log or witness changed while opening checkpoint writer",
            ));
        }
        // Match ordinary writable-open's persistence requirement for entries.
        File::open(path)?.sync_all()?;
        let ordered_barrier_sync =
            compute_ordered_barrier_sync(file.as_ref(), metadata, Some(&witness));
        Ok(Self {
            file,
            log_id: Some(id),
            witness: Some(witness),
            metadata,
            anchor,
            ordered_barrier_sync,
        })
    }

    /// Opens only the log and witness for an explicitly historical checkpoint
    /// view. The caller must hold a shared lock for the log's lifetime.
    pub(crate) fn open_checkpoint_view(path: &Path) -> io::Result<(Self, u64)> {
        let file = File::open(path.join("records.log"))?;
        Self::open_witnessed_view(file, |id| Witness::open_readonly(path, id))
    }

    fn open_witnessed_view(
        file: File,
        open_witness: impl FnOnce(LogId) -> io::Result<(Witness, u64)>,
    ) -> io::Result<(Self, u64)> {
        let (id, metadata) = log_identity(&file)?;
        let id = id.ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::Unsupported,
                "checkpoint views require a witnessed store",
            )
        })?;
        if !metadata && metadata_witness::is_present(&file)? {
            return Err(record::invalid_data(
                "metadata witness exists without its V3 log header",
            ));
        }
        let (anchor, witness, boundary) = if metadata {
            let (anchor, initial) = open_witness(id)?;
            if initial != LOG_HEADER_SIZE as u64 {
                return Err(record::invalid_data("invalid metadata log identity anchor"));
            }
            let (witness, boundary) = metadata_witness::open(file.try_clone()?, id)?;
            (Some(anchor), witness, boundary)
        } else {
            let (witness, boundary) = open_witness(id)?;
            (None, witness, boundary)
        };
        if boundary < LOG_HEADER_SIZE as u64 || boundary > file.metadata()?.len() {
            return Err(record::invalid_data("commit witness is outside the log"));
        }
        Ok((
            Self {
                file: Box::new(file),
                log_id: Some(id),
                witness: Some(witness),
                metadata,
                anchor,
                ordered_barrier_sync: false,
            },
            boundary,
        ))
    }

    pub(crate) fn open(path: &Path, may_initialize: bool) -> io::Result<(Self, LiveIndex)> {
        Self::open_with_recovery_limit_checked(
            path,
            may_initialize,
            StoreRecoveryLimits::default(),
            None,
            || Ok(()),
            None,
        )
    }

    pub(crate) fn open_with_recovery_limit_checked(
        path: &Path,
        may_initialize: bool,
        limits: StoreRecoveryLimits,
        max_log_scan_bytes: Option<u64>,
        before_adoption: impl FnOnce() -> io::Result<()>,
        adoption_tracker: Option<&crate::publication_outcome::TailAdoptionTracker>,
    ) -> io::Result<(Self, LiveIndex)> {
        Self::open_configured(
            path,
            may_initialize,
            (limits, max_log_scan_bytes),
            None,
            (|_| Ok(()), before_adoption, adoption_tracker),
        )
    }

    pub(crate) fn open_with_checkpoint(
        path: &Path,
        may_initialize: bool,
        checkpoint: &Path,
        trusted_digest: &[u8; 32],
        max_live_keys: Option<usize>,
        max_log_bytes: Option<u64>,
    ) -> io::Result<(Self, LiveIndex)> {
        Self::open_with_checkpoint_source(
            path,
            may_initialize,
            CheckpointSource::Plain(checkpoint, trusted_digest),
            max_live_keys,
            max_log_bytes,
        )
    }

    pub(crate) fn open_with_checkpoint_source(
        path: &Path,
        may_initialize: bool,
        checkpoint: CheckpointSource<'_>,
        max_live_keys: Option<usize>,
        max_log_bytes: Option<u64>,
    ) -> io::Result<(Self, LiveIndex)> {
        Self::open_configured(
            path,
            may_initialize,
            (
                StoreRecoveryLimits {
                    max_live_keys,
                    max_log_bytes,
                    ..Default::default()
                },
                None,
            ),
            Some(checkpoint),
            (|_| Ok(()), || Ok(()), None),
        )
    }

    #[cfg(test)]
    pub(crate) fn open_with_initialization_hook(
        path: &Path,
        may_initialize: bool,
        hook: impl FnMut(InitializationPoint) -> io::Result<()>,
    ) -> io::Result<(Self, LiveIndex)> {
        Self::open_configured(
            path,
            may_initialize,
            (StoreRecoveryLimits::default(), None),
            None,
            (hook, || Ok(()), None),
        )
    }

    fn open_configured(
        path: &Path,
        may_initialize: bool,
        (limits, max_log_scan_bytes): (StoreRecoveryLimits, Option<u64>),
        checkpoint: Option<CheckpointSource<'_>>,
        (mut initialization_hook, before_adoption, adoption_tracker): (
            impl FnMut(InitializationPoint) -> io::Result<()>,
            impl FnOnce() -> io::Result<()>,
            Option<&crate::publication_outcome::TailAdoptionTracker>,
        ),
    ) -> io::Result<(Self, LiveIndex)> {
        reject_preallocated_files(path)?;
        let log_path = path.join("records.log");
        let witness_exists = witness::exists(path)?;
        let (file, created) = if may_initialize && !witness_exists {
            match OpenOptions::new()
                .read(true)
                .append(true)
                .create_new(true)
                .open(&log_path)
            {
                Ok(file) => (file, true),
                Err(error) if error.kind() == io::ErrorKind::AlreadyExists => (
                    OpenOptions::new().read(true).append(true).open(&log_path)?,
                    false,
                ),
                Err(error) => return Err(error),
            }
        } else {
            (OpenOptions::new().read(true).append(true).open(&log_path).map_err(|error| {
                if error.kind() == io::ErrorKind::NotFound {
                    record::invalid_data("existing store is missing its log; refusing to create an empty store")
                } else { error }
            })?, false)
        };
        // An existing zero-byte log without a witness is indistinguishable
        // from an interrupted initialization or lost log contents. Do not
        // silently reopen it as a legacy store and acknowledge weaker writes.
        if !created && file.metadata()?.len() == 0 {
            return Err(record::invalid_data(
                "existing empty log is ambiguous; inspect it before upgrading",
            ));
        }
        if created {
            initialization_hook(InitializationPoint::LogCreated)?;
            let mut header = witness::new_header()?;
            let id = witness::parse_header(&header)?;
            if metadata_witness::initialize(&file, &id, LOG_HEADER_SIZE as u64)? {
                metadata_witness::mark_header(&mut header);
            }
            initialization_hook(InitializationPoint::MetadataDecided)?;
            (&file).write_all(&header)?;
            initialization_hook(InitializationPoint::HeaderWritten)?;
            file.sync_all()?;
            initialization_hook(InitializationPoint::LogSynced)?;
            let _ = Witness::create_with_hook(path, id, LOG_HEADER_SIZE as u64, |point| {
                initialization_hook(match point {
                    witness::CreationPoint::FileCreated => InitializationPoint::WitnessFileCreated,
                    witness::CreationPoint::Written => InitializationPoint::WitnessWritten,
                    witness::CreationPoint::FileSynced => InitializationPoint::WitnessSynced,
                    witness::CreationPoint::DirectorySynced => {
                        InitializationPoint::WitnessDirectorySynced
                    }
                })
            })?;
            initialization_hook(InitializationPoint::WitnessCreated)?;
        }
        // Persist directory entries before acknowledging future writes.
        File::open(path)?.sync_all()?;
        if created {
            initialization_hook(InitializationPoint::StoreDirectorySynced)?;
        }
        if let Some(max) = limits.max_log_bytes {
            if file.metadata()?.len() > max {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidInput,
                    "existing log exceeds configured limit",
                ));
            }
        }
        let (id, metadata) = log_identity(&file)?;
        if !metadata && metadata_witness::is_present(&file)? {
            return Err(record::invalid_data(
                "metadata witness exists without its V3 log header",
            ));
        }
        let mut anchor = None;
        let (witness, boundary) = if metadata {
            let (identity, initial_boundary) = Witness::open(path, id.unwrap())?;
            if initial_boundary != LOG_HEADER_SIZE as u64 {
                return Err(record::invalid_data("invalid metadata log identity anchor"));
            }
            anchor = Some(identity);
            let (witness, boundary) = metadata_witness::open(file.try_clone()?, id.unwrap())?;
            (Some(witness), Some(boundary))
        } else {
            match id {
                Some(id) => {
                    let (witness, boundary) = Witness::open(path, id)?;
                    (Some(witness), Some(boundary))
                }
                None if witness::exists(path)? => {
                    return Err(record::invalid_data(
                        "commit witness exists without its versioned log",
                    ));
                }
                None => (None, None),
            }
        };
        let file: Box<dyn LogIo> = Box::new(file);
        let (mut log, index, validated_end) = Self::from_parts(
            file,
            id,
            witness,
            boundary,
            metadata,
            (limits, max_log_scan_bytes),
            checkpoint,
        )?;
        log.anchor = anchor;
        log.adopt_replayed_tail(boundary, validated_end, before_adoption, adoption_tracker)?;
        Ok((log, index))
    }

    fn adopt_replayed_tail(
        &self,
        boundary: Option<u64>,
        validated_end: ReplayedEnd,
        before_adoption: impl FnOnce() -> io::Result<()>,
        adoption_tracker: Option<&crate::publication_outcome::TailAdoptionTracker>,
    ) -> io::Result<()> {
        if boundary.is_some() {
            if let Some(adoption) = validated_end.adoption {
                // A complete but unacknowledged tail may survive a crash.
                // Validate it first, then durably publish the adopted boundary.
                adoption.verify_current_bytes(self)?;
                before_adoption()?;
                self.sync_validated_boundary_tracked(validated_end.length, adoption_tracker)?;
            }
            if self.file.len()? != validated_end.length {
                return Err(record::invalid_data("log length changed after recovery"));
            }
        }
        Ok(())
    }

    // Only used by the explicit, non-mutating empty-legacy upgrade path. The
    // caller holds the store lock and has independently accepted the ambiguity.
    pub(crate) fn open_empty_legacy_for_upgrade(path: &Path) -> io::Result<(Self, LiveIndex)> {
        let file = File::open(path.join("records.log"))?;
        let info = file.metadata()?;
        if !info.is_file()
            || info.len() != 0
            || witness::exists(path)?
            || metadata_witness::is_present(&file)?
        {
            return Err(record::invalid_data(
                "source is not an empty unwitnessed legacy log",
            ));
        }
        let log = Self::verify_io(Box::new(file))?;
        Ok((log, BTreeMap::new()))
    }

    /// Verify every record from a read-only log source without building an
    /// index. Used for backup/restore verification; the returned log has no
    /// witness and cannot acknowledge mutations.
    pub(crate) fn verify_io(file: Box<dyn LogIo>) -> io::Result<Self> {
        Self::verify_io_using(file, None)
    }

    /// Check the digest against the same byte stream the record parser sees.
    pub(crate) fn verify_io_digest(
        file: Box<dyn LogIo>,
        length: u64,
        digest: &[u8; 32],
    ) -> io::Result<Self> {
        Self::verify_io_using(file, Some((length, digest)))
    }

    /// Bind the generated header and verify the copied record digest from
    /// the same stream that checks record framing and checksums.
    pub(crate) fn verify_upgraded_io(
        file: Box<dyn LogIo>,
        length: u64,
        header: &[u8; LOG_HEADER_SIZE],
        records_digest: &[u8; 32],
    ) -> io::Result<Self> {
        let metadata = header.starts_with(metadata_witness::MAGIC);
        let log_id = if metadata {
            metadata_witness::parse_header(header)?
        } else {
            witness::parse_header(header)?
        };
        let log = Self {
            file,
            log_id: Some(log_id),
            witness: None,
            metadata,
            anchor: None,
            ordered_barrier_sync: false,
        };
        let verify_header = || {
            let mut actual = [0; LOG_HEADER_SIZE];
            log.file.read_exact_at(&mut actual, 0)?;
            if actual != *header {
                return Err(record::invalid_data("upgraded log header changed"));
            }
            Ok(())
        };
        verify_header()?;
        log.verify_digest_range(LOG_HEADER_SIZE as u64, length, records_digest)?;
        verify_header()?;
        Ok(log)
    }

    fn verify_io_using(
        file: Box<dyn LogIo>,
        expected: Option<(u64, &[u8; 32])>,
    ) -> io::Result<Self> {
        let (log_id, metadata) = log_identity(file.as_ref())?;
        let log = Self {
            file,
            log_id,
            witness: None,
            metadata,
            anchor: None,
            ordered_barrier_sync: false,
        };
        if let Some((length, digest)) = expected {
            log.verify_digest_range(0, length, digest)?;
        } else {
            log.visit_records(0, None, |_, _| Ok(()))?;
        }
        Ok(log)
    }

    fn verify_digest_range(&self, start: u64, length: u64, digest: &[u8; 32]) -> io::Result<()> {
        use sha2::Digest;
        if self.len()? != length {
            return Err(record::invalid_data("verified log length mismatch"));
        }
        let mut hasher = Sha256::new();
        self.visit_records_with_digest(start, length, length, &mut hasher, |_, _| Ok(()))?;
        if hasher.finalize().as_slice() != digest || self.len()? != length {
            return Err(record::invalid_data(
                "verified log checksum or length mismatch",
            ));
        }
        Ok(())
    }

    #[cfg(test)]
    pub(crate) fn from_io(file: Box<dyn LogIo>) -> io::Result<(Self, LiveIndex)> {
        let (id, metadata) = log_identity(file.as_ref())?;
        // Backup readers contain only the log bytes; their length and digest
        // are verified separately before a fresh witness is installed.
        Self::from_parts(
            file,
            id,
            None,
            None,
            metadata,
            (StoreRecoveryLimits::default(), None),
            None,
        )
        .map(|(log, index, _)| (log, index))
    }

    fn from_parts(
        file: Box<dyn LogIo>,
        log_id: Option<LogId>,
        witness: Option<Witness>,
        boundary: Option<u64>,
        metadata: bool,
        (limits, max_log_scan_bytes): (StoreRecoveryLimits, Option<u64>),
        checkpoint: Option<CheckpointSource<'_>>,
    ) -> io::Result<(Self, LiveIndex, ReplayedEnd)> {
        let ordered_barrier_sync =
            compute_ordered_barrier_sync(file.as_ref(), metadata, witness.as_ref());
        let log = Self {
            file,
            log_id,
            witness,
            metadata,
            anchor: None,
            ordered_barrier_sync,
        };
        let start = if let Some(checkpoint) = checkpoint {
            if limits.max_live_key_bytes.is_some() {
                return Err(io::Error::new(
                    io::ErrorKind::Unsupported,
                    "checkpoint does not track historical live key bytes",
                ));
            }
            let witnessed = boundary.ok_or_else(|| {
                io::Error::new(
                    io::ErrorKind::Unsupported,
                    "checkpoint requires a witnessed store",
                )
            })?;
            Some(match checkpoint {
                CheckpointSource::Plain(path, digest) => {
                    checkpoint::load(path, &log, witnessed, limits.max_live_keys, digest)?
                }
                #[cfg(feature = "encrypted-backup")]
                CheckpointSource::Encrypted(path, digest, key) => checkpoint::load_encrypted(
                    path,
                    &log,
                    witnessed,
                    limits.max_live_keys,
                    digest,
                    key,
                )?,
            })
        } else {
            None
        };
        let mut peak = start.as_ref().map_or(0, |checkpoint| checkpoint.peak);
        let validated_end = log.file.len()?;
        if let Some(limit) = max_log_scan_bytes {
            // Pending-tail adoption confirms the entire replayed log on the
            // same descriptor before updating its witness.
            let confirmation = if boundary.is_some_and(|end| end < validated_end) {
                validated_end
            } else {
                0
            };
            if validated_end
                .checked_add(confirmation)
                .is_none_or(|bytes| bytes > limit)
            {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidInput,
                    "full recovery log scan byte limit exceeded",
                ));
            }
        }
        let (index, replayed_end) =
            log.recover_from(validated_end, boundary, limits, start, &mut peak)?;
        Ok((log, index, replayed_end))
    }

    #[cfg(target_os = "linux")]
    pub(crate) fn scan_file(&self) -> Option<Arc<File>> {
        self.file.shared_file()
    }

    pub(crate) fn read(&self, location: ValueLocation) -> io::Result<Vec<u8>> {
        let mut value = vec![0; location.length()];
        self.read_into(location, &mut value)?;
        Ok(value)
    }

    pub(crate) fn read_into(&self, location: ValueLocation, value: &mut [u8]) -> io::Result<()> {
        if value.len() != location.length() {
            return Err(record::invalid_data("stored value buffer length mismatch"));
        }
        self.file.read_exact_at(value, location.offset)?;
        if crc32_ieee(value) != location.checksum {
            return Err(record::invalid_data("stored value checksum mismatch"));
        }
        Ok(())
    }

    /// Reads multiple already-admitted optional value locations, coalescing
    /// nearby small values into bounded 64 KiB `pread` windows while preserving
    /// input order and per-value CRC-32 verification.
    pub(crate) fn read_many_locations<const PREFETCH: bool>(
        &self,
        locations: &[Option<ValueLocation>],
        results: Vec<Option<Vec<u8>>>,
    ) -> io::Result<Vec<Option<Vec<u8>>>> {
        // Missing locations leave the corresponding slot intact, including
        // any verified inline value supplied by the checkpoint reader.
        assert_eq!(locations.len(), results.len());
        self.read_locations_indexed::<PREFETCH>(
            results,
            locations
                .iter()
                .enumerate()
                .filter_map(|(idx, loc)| loc.map(|loc| (idx, loc))),
        )
    }

    /// Reads values for already-admitted `(key, location)` entries, coalescing
    /// nearby small values into bounded 64 KiB `pread` windows while preserving
    /// entry order and per-value CRC-32 verification.
    pub(crate) fn read_entries(
        &self,
        entries: Vec<(Vec<u8>, ValueLocation)>,
    ) -> io::Result<Vec<crate::Entry>> {
        let values = self.read_locations_indexed::<false>(
            vec![None; entries.len()],
            entries
                .iter()
                .enumerate()
                .map(|(idx, (_, loc))| (idx, *loc)),
        )?;
        Ok(entries
            .into_iter()
            .zip(values)
            .map(|((key, _), value)| (key, value.expect("admitted entry value present")))
            .collect())
    }

    fn read_locations_indexed<const PREFETCH: bool>(
        &self,
        mut results: Vec<Option<Vec<u8>>>,
        entries: impl Iterator<Item = (usize, ValueLocation)>,
    ) -> io::Result<Vec<Option<Vec<u8>>>> {
        let mut small = Vec::new();
        let mut direct = Vec::new();
        for (idx, location) in entries {
            if location.length() == 0 || location.length() > SCAN_READ_AHEAD_BYTES {
                direct.push((idx, location));
            } else {
                let end = location
                    .offset
                    .checked_add(location.length() as u64)
                    .ok_or_else(|| record::invalid_data("stored value offset overflow"))?;
                // Grow once for dense server batches. Keep all-missing and
                // inline-only reads allocation-free here, and limit spare
                // capacity for sparse embedded batches of up to 1024 keys.
                if small.is_empty() {
                    small.reserve_exact(results.len().min(64));
                }
                small.push((location.offset, end, idx, location));
            }
        }
        small.sort_unstable_by_key(|&(offset, end, idx, _)| (offset, end, idx));
        let mut buf = Vec::new();
        let mut span_idx = 0;
        // Only checkpoint bulk reads opt in. Wait for evidence of scattered,
        // slow reads before issuing any hints. Span coalescing, reads and CRC
        // checks below are identical even if the kernel ignores every hint.
        #[cfg(target_os = "linux")]
        let mut hints = BulkReadHints::new(PREFETCH, &small);
        while span_idx < small.len() {
            #[cfg(target_os = "linux")]
            if PREFETCH {
                hints.issue(self, &small, span_idx);
            }
            let span_start = small[span_idx].0;
            let mut span_end = small[span_idx].1;
            let mut end_idx = span_idx + 1;
            while end_idx < small.len() {
                let (next_offset, next_end, _, _) = small[end_idx];
                let gap = next_offset.saturating_sub(span_end);
                let combined_end = span_end.max(next_end);
                if gap > SCAN_READ_AHEAD_MAX_GAP
                    || combined_end - span_start > SCAN_READ_AHEAD_BYTES as u64
                {
                    break;
                }
                span_end = combined_end;
                end_idx += 1;
            }
            let span = &small[span_idx..end_idx];
            if span.len() >= 2 {
                let span_len = (span_end - span_start) as usize;
                if buf.len() < span_len {
                    buf.resize(span_len, 0);
                }
                self.file.read_exact_at(&mut buf[..span_len], span_start)?;
                // Equal ranges are adjacent after sorting. Reuse a CRC only
                // within this immutable buffer and compare every expected CRC.
                let mut previous = None;
                for &(offset, end, orig_idx, location) in span {
                    let from = (offset - span_start) as usize;
                    let to = (end - span_start) as usize;
                    let slice = &buf[from..to];
                    let checksum = match previous {
                        Some((start, stop, crc)) if start == offset && stop == end => crc,
                        _ => crc32_ieee(slice),
                    };
                    previous = Some((offset, end, checksum));
                    if checksum != location.checksum {
                        return Err(record::invalid_data("stored value checksum mismatch"));
                    }
                    results[orig_idx] = Some(slice.to_vec());
                }
            } else {
                let (_, _, orig_idx, location) = span[0];
                results[orig_idx] = Some(self.read(location)?);
            }
            span_idx = end_idx;
        }
        for (orig_idx, location) in direct {
            results[orig_idx] = Some(self.read(location)?);
        }
        Ok(results)
    }

    pub(crate) fn value_matches(
        &self,
        location: Option<ValueLocation>,
        expected: Option<&[u8]>,
    ) -> io::Result<bool> {
        let Some(location) = location else {
            return Ok(expected.is_none());
        };
        let mut small = [0; INLINE_VALUE_COMPARE_BYTES];
        if location.length() <= small.len() {
            let bytes = &mut small[..location.length()];
            self.read_into(location, bytes)?;
            return Ok(expected == Some(bytes));
        }
        self.stream_value_matches(location, expected)
    }

    #[inline(never)]
    fn stream_value_matches(
        &self,
        location: ValueLocation,
        expected: Option<&[u8]>,
    ) -> io::Result<bool> {
        let mut expected = expected.filter(|bytes| bytes.len() == location.length());
        let mut buffer = [0; crate::recovery::RECOVERY_READ_BUFFER_BYTES];
        // A mismatch still requires reading and checking the entire value.
        // Corruption or truncation must never be reported as a failed match.
        self.visit_value_chunks(location, &mut buffer, |chunk| {
            if let Some(bytes) = expected {
                let (expected_chunk, rest) = bytes.split_at(chunk.len());
                expected = (expected_chunk == chunk).then_some(rest);
            }
            Ok(())
        })?;
        Ok(expected.is_some())
    }

    /// Only return a digest after verifying the full stored value, including
    /// the empty-value checksum. Encrypted logs use the same logical reader.
    #[cfg(feature = "server")]
    pub(crate) fn value_sha256(&self, location: ValueLocation) -> io::Result<[u8; 32]> {
        use sha2::Digest;
        let mut digest = Sha256::new();
        let mut scratch = vec![0; location.length().clamp(1, 64 * 1024)];
        self.visit_value_chunks(location, &mut scratch, |chunk| {
            digest.update(chunk);
            Ok(())
        })?;
        Ok(digest.finalize().into())
    }

    /// Streams a value to a private consumer. A bad checksum can be detected
    /// after chunks have been delivered, so discard partial output on error.
    pub(crate) fn visit_value_chunks(
        &self,
        location: ValueLocation,
        buffer: &mut [u8],
        mut visit: impl FnMut(&[u8]) -> io::Result<()>,
    ) -> io::Result<()> {
        assert!(!buffer.is_empty());
        let mut checksum = crc32fast::Hasher::new();
        let mut offset = location.offset;
        let mut remaining = location.length();
        while remaining > 0 {
            let count = remaining.min(buffer.len());
            let chunk = &mut buffer[..count];
            self.file.read_exact_at(chunk, offset)?;
            checksum.update(chunk);
            visit(chunk)?;
            offset = offset
                .checked_add(count as u64)
                .ok_or_else(|| record::invalid_data("stored value offset overflow"))?;
            remaining -= count;
        }
        if checksum.finalize() != location.checksum {
            return Err(record::invalid_data("stored value checksum mismatch"));
        }
        Ok(())
    }

    /// Compares a value in this log with one in `other` through two fixed
    /// buffers. Both values are always read to their end and their checksums
    /// verified, so corruption anywhere, including after the first differing
    /// chunk, is an error rather than a mismatch.
    pub(crate) fn value_equals(
        &self,
        location: ValueLocation,
        other: &Self,
        other_location: ValueLocation,
        (buffer, other_buffer): (&mut [u8], &mut [u8]),
    ) -> io::Result<bool> {
        assert!(!buffer.is_empty() && buffer.len() == other_buffer.len());
        let mut equal = location.length() == other_location.length();
        let mut sides = [
            (
                self,
                location,
                crc32fast::Hasher::new(),
                location.offset,
                location.length(),
            ),
            (
                other,
                other_location,
                crc32fast::Hasher::new(),
                other_location.offset,
                other_location.length(),
            ),
        ];
        while sides.iter().any(|(_, _, _, _, remaining)| *remaining > 0) {
            let mut counts = [0; 2];
            for (index, (log, _, checksum, offset, remaining)) in sides.iter_mut().enumerate() {
                let count = (*remaining).min(buffer.len());
                let chunk = if index == 0 {
                    &mut buffer[..count]
                } else {
                    &mut other_buffer[..count]
                };
                log.file.read_exact_at(chunk, *offset)?;
                checksum.update(chunk);
                *offset = offset
                    .checked_add(count as u64)
                    .ok_or_else(|| record::invalid_data("stored value offset overflow"))?;
                *remaining -= count;
                counts[index] = count;
            }
            equal &= buffer[..counts[0]] == other_buffer[..counts[1]];
        }
        for (_, location, checksum, _, _) in sides {
            if checksum.finalize() != location.checksum {
                return Err(record::invalid_data("stored value checksum mismatch"));
            }
        }
        Ok(equal)
    }

    pub(crate) fn read_i64_or_zero(&self, location: Option<ValueLocation>) -> io::Result<i64> {
        let Some(location) = location else {
            return Ok(0);
        };
        let mut bytes = [0; 8];
        if location.length() != bytes.len() {
            // Validate malformed values too, preserving the checksum error.
            self.value_matches(Some(location), None)?;
            return Err(record::invalid_data(
                "increment requires an eight-byte signed integer",
            ));
        }
        self.read_into(location, &mut bytes)?;
        Ok(i64::from_le_bytes(bytes))
    }

    pub(crate) fn len(&self) -> io::Result<u64> {
        self.file.len()
    }

    pub(crate) fn read_bytes(&self, buffer: &mut [u8], offset: u64) -> io::Result<()> {
        self.file.read_exact_at(buffer, offset)
    }

    /// See [`crate::log_io::verify_direct_enabled`].
    pub(crate) fn direct_verification_reader(
        &self,
    ) -> io::Result<Option<crate::log_io::DirectReader>> {
        if crate::log_io::verify_direct_enabled() {
            self.file.direct_verification_reader()
        } else {
            Ok(None)
        }
    }

    /// See [`crate::log_io::verify_noreuse_enabled`].
    pub(crate) fn verification_reader(&self) -> io::Result<Option<File>> {
        if crate::log_io::verify_noreuse_enabled() {
            self.file.verification_reader()
        } else {
            Ok(None)
        }
    }

    fn checked_append_offset(&self) -> io::Result<u64> {
        self.require_attached_witness()?;
        let offset = self.file.len()?;
        if let Some(anchor) = &self.anchor {
            anchor.verify(LOG_HEADER_SIZE as u64)?;
        }
        if self.metadata && self.witness.is_none() {
            return Err(io::Error::other(
                "metadata log has no attached commit witness",
            ));
        }
        if let Some(witness) = &self.witness {
            witness.verify(offset)?;
        }
        Ok(offset)
    }

    pub(crate) fn append_batch_unsynced<'a>(
        &self,
        mut records: impl ExactSizeIterator<Item = AppendRecord<'a>>,
    ) -> io::Result<Vec<ValueLocation>> {
        let mut offset = self.checked_append_offset()?;
        let count = records.len();
        let mut locations = Vec::with_capacity(count);
        let mut locate = |record: &AppendRecord<'_>| {
            let value_offset = offset
                .checked_add(HEADER_SIZE as u64)
                .and_then(|value| value.checked_add(record.key_len as u64))
                .ok_or_else(|| io::Error::other("log offset overflow"))?;
            offset = offset
                .checked_add(record.encoded.len() as u64)
                .ok_or_else(|| io::Error::other("log offset overflow"))?;
            Ok::<_, io::Error>(ValueLocation::new(
                value_offset,
                record.value_len,
                record.checksum,
            ))
        };
        if count == 1 {
            let record = records.next().expect("exact-size iterator with one record");
            locations.push(locate(&record)?);
            self.file.append_all(record.encoded)?;
            return Ok(locations);
        }
        let mut buffers = Vec::with_capacity(count);
        for record in records {
            locations.push(locate(&record)?);
            buffers.push(IoSlice::new(record.encoded));
        }
        self.file.append_vectored(&mut buffers)?;
        Ok(locations)
    }

    /// Appends a record whose index locations were prepared against this end.
    pub(crate) fn append_checkpoint_record(&self, offset: u64, encoded: &[u8]) -> io::Result<()> {
        if self.checked_append_offset()? != offset {
            return Err(record::invalid_data(
                "log length changed before checkpoint append",
            ));
        }
        self.file.append_all(encoded)
    }

    pub(crate) fn private_copy(&self) -> io::Result<PrivateCopyLog<'_>> {
        let initial = self.checked_append_offset()?;
        Ok(PrivateCopyLog {
            log: self,
            initial,
            end: initial,
        })
    }

    fn sync_log_before_witness(&self) -> io::Result<()> {
        if self.ordered_barrier_sync {
            debug_assert!(!self.metadata && self.witness.is_some());
            if !self.metadata && self.witness.is_some() {
                return self.file.sync_ordered_before_witness();
            }
        }
        self.file.sync_data()
    }

    pub(crate) fn sync_data(&self) -> io::Result<()> {
        self.require_attached_witness()?;
        // V3's witness uses fsync on the log inode, covering data AND xattrs.
        // V2 requires ordered log synchronization followed by witness sync; on
        // macOS APFS/HFS+ volumes where log and witness share a device,
        // F_BARRIERFSYNC orders the log before the witness's F_FULLFSYNC.
        if self.metadata {
            return self
                .witness
                .as_ref()
                .ok_or_else(|| io::Error::other("metadata log has no attached commit witness"))?
                .advance(self.file.len()?);
        }
        self.sync_log_before_witness()?;
        if let Some(witness) = &self.witness {
            witness.advance_with_sync(self.file.len()?, self.ordered_barrier_sync)?;
        }
        Ok(())
    }

    // Adopt only the boundary whose records the caller actually validated.
    pub(crate) fn sync_validated_boundary(&self, boundary: u64) -> io::Result<()> {
        self.sync_validated_boundary_tracked(boundary, None)
    }

    pub(crate) fn sync_validated_boundary_tracked(
        &self,
        boundary: u64,
        tracker: Option<&crate::publication_outcome::TailAdoptionTracker>,
    ) -> io::Result<()> {
        self.require_attached_witness()?;
        if self.file.len()? != boundary {
            return Err(record::invalid_data(
                "log length changed before tail adoption",
            ));
        }
        if !self.metadata {
            self.sync_log_before_witness()?;
        }
        if let Some(witness) = &self.witness {
            witness.advance_tracked_with_sync(boundary, tracker, self.ordered_barrier_sync)?;
        }
        Ok(())
    }

    pub(crate) fn verify_staged_file(&self, directory: &Path, length: u64) -> io::Result<()> {
        let entry = std::fs::symlink_metadata(directory.join("records.log"))?;
        if !entry.is_file()
            || entry.len() != length
            || self.file.file_identity()? != Some((entry.dev(), entry.ino()))
            || self.len()? != length
        {
            return Err(record::invalid_data(
                "staged log identity or length changed after verification",
            ));
        }
        Ok(())
    }

    pub(crate) fn install_restore_witness_with_hook(
        &self,
        directory: &Path,
        length: u64,
        hook: impl FnMut(witness::CreationPoint) -> io::Result<()>,
    ) -> io::Result<()> {
        self.verify_staged_file(directory, length)?;
        if let Some(id) = self.log_id {
            let boundary = if self.metadata {
                let file = self.file.shared_file().ok_or_else(|| {
                    io::Error::other("verified staged log is missing its file handle")
                })?;
                metadata_witness::install(&file, &id, length)?;
                LOG_HEADER_SIZE as u64
            } else {
                length
            };
            let _ = Witness::create_with_hook(directory, id, boundary, hook)?;
        }
        Ok(())
    }

    #[cfg(feature = "packed-sql")]
    pub(crate) fn plaintext_projection_allowed(&self) -> bool {
        !self.file.is_encrypted()
    }

    pub(crate) fn is_legacy(&self) -> bool {
        self.log_id.is_none()
    }

    pub(crate) fn id(&self) -> Option<LogId> {
        self.log_id
    }

    pub(crate) fn require_same_checkpoint_log(&self, view: &Self) -> io::Result<()> {
        let identity = self.file.file_identity()?;
        if self.log_id != view.log_id
            || identity.is_none()
            || identity != view.file.file_identity()?
        {
            return Err(record::invalid_data(
                "log identity changed while opening checkpoint writer",
            ));
        }
        Ok(())
    }

    // A validated checkpoint view only reads immutable log locations. It keeps
    // the captured boundary separately and does not use these descriptors after
    // validation. An active writer keeps its own full witness and identity.
    pub(crate) fn release_view_witness(&mut self) -> io::Result<()> {
        if self.log_id.is_none() || self.witness.is_none() {
            return Err(io::Error::other("checkpoint view has no commit witness"));
        }
        self.witness = None;
        self.anchor = None;
        self.ordered_barrier_sync = false;
        Ok(())
    }

    // A checkpoint view has already verified its own read-only handle. Share
    // the writer's V3 file only when both handles identify the same inode and
    // the view has discarded its witness. Any uncertainty keeps the original
    // independent read handle. Reads use positional I/O and do not change the
    // append handle's file offset.
    pub(crate) fn try_share_checkpoint_view_file(&mut self, writer: &Log) -> bool {
        if !self.metadata
            || !writer.metadata
            || self.log_id.is_none()
            || self.log_id != writer.log_id
            || self.witness.is_some()
            || self.anchor.is_some()
            || writer.witness.is_none()
            || writer.anchor.is_none()
        {
            return false;
        }
        let Some(shared) = writer.file.shared_file() else {
            return false;
        };
        let (Ok(Some(view_identity)), Ok(Some(writer_identity)), Ok(Some(shared_identity))) = (
            self.file.file_identity(),
            writer.file.file_identity(),
            LogIo::file_identity(shared.as_ref()),
        ) else {
            return false;
        };
        if view_identity != writer_identity || writer_identity != shared_identity {
            return false;
        }
        self.file = Box::new(shared);
        true
    }

    #[cfg(test)]
    pub(crate) fn shared_file_for_test(&self) -> Option<Arc<File>> {
        self.file.shared_file()
    }

    fn require_attached_witness(&self) -> io::Result<()> {
        if self.log_id.is_some() && self.witness.is_none() {
            return Err(io::Error::other("log has no attached commit witness"));
        }
        Ok(())
    }

    #[cfg(test)]
    pub(crate) fn attach_test_witness(&mut self, witness: Witness) {
        self.ordered_barrier_sync =
            compute_ordered_barrier_sync(self.file.as_ref(), self.metadata, Some(&witness));
        self.witness = Some(witness);
    }

    #[cfg(test)]
    pub(crate) fn replace_io_for_test(&mut self, file: Box<dyn LogIo>) {
        self.ordered_barrier_sync =
            compute_ordered_barrier_sync(file.as_ref(), self.metadata, self.witness.as_ref());
        self.file = file;
    }

    #[cfg(test)]
    pub(crate) fn uses_ordered_barrier_sync(&self) -> bool {
        self.ordered_barrier_sync
    }

    pub(crate) fn verify_witness(&self) -> io::Result<()> {
        self.verify_witness_boundary(None)
    }

    /// Verify the captured witness when an independently replayed tail still
    /// extends past it. Callers must validate the physical log separately.
    pub(crate) fn verify_witness_at(&self, boundary: u64) -> io::Result<()> {
        self.verify_witness_boundary(Some(boundary))
    }

    fn verify_witness_boundary(&self, boundary: Option<u64>) -> io::Result<()> {
        self.require_attached_witness()?;
        if log_identity(self.file.as_ref())? != (self.log_id, self.metadata) {
            return Err(record::invalid_data(
                "log identity changed while the store was open",
            ));
        }
        if let Some(anchor) = &self.anchor {
            anchor.verify(LOG_HEADER_SIZE as u64)?;
        }
        if let Some(witness) = &self.witness {
            witness.verify(boundary.map_or_else(|| self.file.len(), Ok)?)?;
        }
        Ok(())
    }

    pub(crate) fn verify_index(&self, expected: &LiveIndex) -> io::Result<usize> {
        Ok(self.verify_index_peaks(expected)?.0)
    }

    pub(crate) fn verify_checkpoint_index(
        &self,
        expected: &LiveIndex,
    ) -> io::Result<(usize, checkpoint::VerifiedLog)> {
        use sha2::Digest;
        let mut hasher = Sha256::new();
        let (peak, _, length) =
            self.verify_index_replay(expected, None, None, Some(&mut hasher))?;
        Ok((peak, checkpoint::VerifiedLog::from_replay(length, hasher)))
    }

    /// Reconstruct both high-water marks from a fully verified ordered replay.
    /// The caller must exclude writes for the entire verification. This is not
    /// a stable export view or a provenance record.
    pub(crate) fn verify_index_peaks(&self, expected: &LiveIndex) -> io::Result<(usize, usize)> {
        self.verify_index_peaks_with_limits(expected, None)
    }

    pub(crate) fn verify_index_peaks_with_limits(
        &self,
        expected: &LiveIndex,
        limits: Option<PeakVerificationLimits>,
    ) -> io::Result<(usize, usize)> {
        self.verify_index_peaks_at_boundary(expected, limits, None)
    }

    pub(crate) fn verify_index_peaks_at_boundary(
        &self,
        expected: &LiveIndex,
        limits: Option<PeakVerificationLimits>,
        boundary: Option<u64>,
    ) -> io::Result<(usize, usize)> {
        let (count, bytes, _) = self.verify_index_replay(expected, limits, boundary, None)?;
        Ok((count, bytes))
    }

    fn verify_index_replay(
        &self,
        expected: &LiveIndex,
        limits: Option<PeakVerificationLimits>,
        boundary: Option<u64>,
        hasher: Option<&mut Sha256>,
    ) -> io::Result<(usize, usize, u64)> {
        self.verify_witness()?;
        let total = self.file.len()?;
        if limits.is_some_and(|limit| total > limit.max_log_bytes) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "verification log byte limit exceeded",
            ));
        }
        let mut reader = RecoveryReader::at(self.file.as_ref(), total, 0)?;
        if let Some(hasher) = hasher {
            reader = reader.with_digest(hasher);
        }
        let (index, peak_count, peak_bytes) =
            self.replay_index_peaks(reader, total, boundary, limits)?;
        if &index != expected {
            return Err(record::invalid_data(
                "live index does not match verified log",
            ));
        }
        if self.file.len()? != total {
            return Err(record::invalid_data(
                "log length changed during verification",
            ));
        }
        self.verify_witness()?;
        Ok((peak_count, peak_bytes, total))
    }

    /// Reconstruct a verified prefix while the caller holds the writer barrier.
    /// The source and expected index must remain stable and trusted throughout both
    /// scans. Limits bound logical replay state and full source bytes, not total
    /// allocator usage: BTreeMap and record decoding include infallible allocations.
    #[allow(dead_code)] // Reserved for internal consumers of verified prefixes.
    pub(crate) fn reconstruct_prefix_index_peaks(
        &self,
        expected: &LiveIndex,
        boundary: u64,
        limits: PeakVerificationLimits,
    ) -> io::Result<(LiveIndex, usize, usize)> {
        if self.witness.is_none() {
            return Err(io::Error::other("log has no attached commit witness"));
        }
        self.verify_index_peaks_at_boundary(expected, Some(limits), Some(boundary))?;
        let reader = RecoveryReader::at(self.file.as_ref(), boundary, 0)?;
        let result = self.replay_index_peaks(reader, boundary, None, Some(limits))?;
        self.verify_witness()?;
        Ok(result)
    }

    fn replay_index_peaks(
        &self,
        reader: RecoveryReader<'_>,
        end: u64,
        boundary: Option<u64>,
        limits: Option<PeakVerificationLimits>,
    ) -> io::Result<(LiveIndex, usize, usize)> {
        let mut index = LiveIndex::new();
        let (mut bytes, mut peak_count, mut peak_bytes) = (0_usize, 0_usize, 0_usize);
        self.visit_locations(reader, end, boundary, None, |key, location| {
            match location {
                Some(location) => {
                    if let Some(existing) = index.get_mut(key.as_ref()) {
                        *existing = location;
                    } else {
                        let next_bytes = verified_key_bytes(bytes, key.len(), limits.is_some())?;
                        if limits.is_some_and(|limit| {
                            index.len() >= limit.max_live_keys
                                || next_bytes > limit.max_live_key_bytes
                        }) {
                            return Err(io::Error::new(
                                io::ErrorKind::InvalidInput,
                                "verification live key limit exceeded",
                            ));
                        }
                        bytes = next_bytes;
                        index.insert(LiveKey::from(key), location);
                    }
                }
                None => {
                    if index.remove(key.as_ref()).is_some() {
                        bytes = bytes.checked_sub(key.len()).ok_or_else(|| {
                            record::invalid_data("replayed live key bytes underflow")
                        })?;
                    }
                }
            }
            peak_count = peak_count.max(index.len());
            peak_bytes = peak_bytes.max(bytes);
            Ok(())
        })?;
        Ok((index, peak_count, peak_bytes))
    }

    fn recover_from(
        &self,
        total: u64,
        boundary: Option<u64>,
        limits: StoreRecoveryLimits,
        start: Option<checkpoint::Loaded>,
        peak: &mut usize,
    ) -> io::Result<(LiveIndex, ReplayedEnd)> {
        use sha2::Digest;
        let (mut index, offset, log_hasher) = match start {
            Some(checkpoint) => (checkpoint.index, checkpoint.prefix, checkpoint.log_hasher),
            None => (BTreeMap::new(), 0, Sha256::new()),
        };
        let mut adoption_hasher = boundary.filter(|&end| end < total).map(|_| log_hasher);
        let mut reader = RecoveryReader::at(self.file.as_ref(), total, offset)?;
        if let Some(hasher) = adoption_hasher.as_mut() {
            reader = reader.with_digest(hasher);
        }
        let mut live_key_bytes = 0_usize;
        let limit = limits
            .max_recovery_operations
            .map(|count| (count, "recovery operation limit exceeded"));
        self.visit_locations(reader, total, boundary, limit, |key, location| {
            match location {
                Some(location) => {
                    // Inline keys need no heap allocation, so insertion can replace
                    // an existing location with a single ordered lookup.
                    let inline_key =
                        if limits.max_live_keys.is_none() && limits.max_live_key_bytes.is_none() {
                            LiveKey::inline(key.as_ref())
                        } else {
                            None
                        };
                    if let Some(key) = inline_key {
                        index.insert(key, location);
                    } else if let Some(existing) = index.get_mut(key.as_ref()) {
                        *existing = location;
                    } else {
                        if limits.max_live_keys.is_some_and(|max| index.len() >= max) {
                            return Err(io::Error::new(
                                io::ErrorKind::InvalidInput,
                                "recovery live key limit would be exceeded",
                            ));
                        }
                        if let Some(max) = limits.max_live_key_bytes {
                            live_key_bytes =
                                add_recovery_key_bytes(live_key_bytes, key.len(), max)?;
                        }
                        index.insert(LiveKey::from(key), location);
                    }
                }
                None => {
                    if index.remove(key.as_ref()).is_some() && limits.max_live_key_bytes.is_some() {
                        live_key_bytes -= key.len();
                    }
                }
            }
            *peak = (*peak).max(index.len());
            Ok(())
        })?;
        Ok((
            index,
            ReplayedEnd {
                length: total,
                adoption: adoption_hasher
                    .map(|hasher| checkpoint::VerifiedLog::from_replay(total, hasher)),
            },
        ))
    }

    /// Visits fully verified log mutations without materializing record values.
    ///
    /// Payloads are checksummed through `RECOVERY_READ_BUFFER_BYTES` and are
    /// not retained. Single-record keys borrow a reusable scratch buffer.
    /// A batch keeps each owned child key and value location
    /// until that record's outer checksum, outer key, and nested records have
    /// all been checked, then gives them to `visit` in order. The format
    /// allows at most 1,024 children. `visit` may retain keys; this function
    /// does not bound that index, returned values, or the time required to
    /// scan the log. Callers must keep visitor results private until the
    /// complete replay succeeds.
    pub(crate) fn visit_records(
        &self,
        offset: u64,
        boundary: Option<u64>,
        visit: impl FnMut(Cow<'_, [u8]>, Option<ValueLocation>) -> io::Result<()>,
    ) -> io::Result<()> {
        self.visit_records_to(offset, self.file.len()?, boundary, visit)
    }

    /// Visits a fixed, previously synchronized record range. The caller must
    /// capture both boundaries while excluding in-flight writes and keep the
    /// append-only log alive. Later appends are not read. A truncated range or
    /// a boundary in the middle of a record fails closed.
    pub(crate) fn visit_synchronized_range(
        &self,
        offset: u64,
        end: u64,
        visit: impl FnMut(Cow<'_, [u8]>, Option<ValueLocation>) -> io::Result<()>,
    ) -> io::Result<()> {
        if self.file.len()? < end {
            return Err(io::Error::new(
                io::ErrorKind::UnexpectedEof,
                "log was shortened during bounded replay",
            ));
        }
        self.visit_records_to(offset, end, None, visit)
    }

    fn visit_records_to(
        &self,
        offset: u64,
        total: u64,
        boundary: Option<u64>,
        visit: impl FnMut(Cow<'_, [u8]>, Option<ValueLocation>) -> io::Result<()>,
    ) -> io::Result<()> {
        let reader = RecoveryReader::at(self.file.as_ref(), total, offset)?;
        self.visit_locations(reader, total, boundary, None, visit)
    }

    /// Replay an admitted checkpoint suffix and hash its exact bytes if it
    /// contains an unwitnessed tail. The caller pins the range and checks its
    /// length before adopting any bytes.
    pub(crate) fn visit_checkpoint_suffix(
        &self,
        start: u64,
        end: u64,
        boundary: u64,
        max_operations: Option<u64>,
        visit: impl FnMut(Cow<'_, [u8]>, Option<ValueLocation>) -> io::Result<()>,
    ) -> io::Result<Option<[u8; 32]>> {
        use sha2::Digest;
        let mut digest = (end > boundary).then(Sha256::new);
        let mut reader = RecoveryReader::at(self.file.as_ref(), end, start)?;
        if let Some(digest) = &mut digest {
            reader = reader.with_digest(digest);
        }
        let limit =
            max_operations.map(|count| (count, "checkpoint suffix operation limit exceeded"));
        self.visit_locations(reader, end, Some(boundary), limit, visit)?;
        Ok(digest.map(|digest| digest.finalize().into()))
    }

    // Continue hashing a verified prefix with exactly the bytes validated
    // during replay of the next range.
    pub(crate) fn visit_records_with_digest(
        &self,
        start: u64,
        end: u64,
        boundary: u64,
        digest: &mut Sha256,
        visit: impl FnMut(Cow<'_, [u8]>, Option<ValueLocation>) -> io::Result<()>,
    ) -> io::Result<()> {
        self.visit_records_with_digest_and_limit(start, end, boundary, digest, None, visit)
    }

    pub(crate) fn visit_records_with_digest_and_limit(
        &self,
        start: u64,
        end: u64,
        boundary: u64,
        digest: &mut Sha256,
        max_operations: Option<u64>,
        visit: impl FnMut(Cow<'_, [u8]>, Option<ValueLocation>) -> io::Result<()>,
    ) -> io::Result<()> {
        let reader = RecoveryReader::at(self.file.as_ref(), end, start)?.with_digest(digest);
        let limit = max_operations.map(|count| (count, "rebuild operation limit exceeded"));
        self.visit_locations(reader, end, Some(boundary), limit, visit)
    }

    fn visit_locations(
        &self,
        reader: RecoveryReader<'_>,
        total: u64,
        boundary: Option<u64>,
        max_operations: Option<(u64, &'static str)>,
        mut visit: impl FnMut(Cow<'_, [u8]>, Option<ValueLocation>) -> io::Result<()>,
    ) -> io::Result<()> {
        self.visit_hashed_records_to::<crc32fast::Hasher>(
            reader,
            total,
            boundary,
            max_operations,
            |key, value| {
                visit(
                    key,
                    value.map(|value| ValueLocation::new(value.offset, value.length, value.digest)),
                )
            },
        )
    }

    /// Verify a private output log and provide the SHA-256 of each value
    /// as part of the same scan that validates its enclosing record.
    pub(crate) fn verify_private_puts(
        &self,
        end: u64,
        digest: Option<&mut Sha256>,
        mut visit: impl FnMut(&[u8], usize, [u8; 32]) -> io::Result<()>,
    ) -> io::Result<()> {
        let verify_end = || {
            if self.len()? != end {
                return Err(record::invalid_data("restored log length mismatch"));
            }
            self.verify_witness()
        };
        verify_end()?;
        let mut reader = RecoveryReader::at(self.file.as_ref(), end, 0)?;
        if let Some(digest) = digest {
            reader = reader.with_digest(digest);
        }
        self.visit_hashed_records_to::<sha2::Sha256>(
            reader,
            end,
            Some(end),
            None,
            |key, value| {
                let value =
                    value.ok_or_else(|| record::invalid_data("unexpected restored deletion"))?;
                visit(&key, value.length, value.digest)
            },
        )?;
        verify_end()
    }

    fn visit_hashed_records_to<D: ValueHash>(
        &self,
        mut reader: RecoveryReader<'_>,
        total: u64,
        boundary: Option<u64>,
        mut operation_limit: Option<(u64, &'static str)>,
        mut visit: impl FnMut(Cow<'_, [u8]>, Option<StreamValue<D::Output>>) -> io::Result<()>,
    ) -> io::Result<()> {
        let mut admit = |operations: usize| {
            if let Some((remaining, message)) = &mut operation_limit {
                *remaining = remaining
                    .checked_sub(operations as u64)
                    .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, *message))?;
            }
            Ok(())
        };
        let mut offset = reader.position();
        if let Some(expected_id) = self.log_id.filter(|_| offset == 0) {
            let mut header = [0_u8; LOG_HEADER_SIZE];
            reader.read_exact(&mut header)?;
            let id = if self.metadata {
                metadata_witness::parse_header(&header)?
            } else {
                witness::parse_header(&header)?
            };
            if id != expected_id {
                return Err(record::invalid_data("log identity changed during replay"));
            }
            offset = LOG_HEADER_SIZE as u64;
            debug_assert_eq!(reader.position(), offset);
        }
        let mut saw_boundary = boundary.is_none_or(|value| value == offset);
        let mut key_buffer = [0; record::MAX_KEY];
        while offset < total {
            if total - offset < HEADER_SIZE as u64 {
                return Err(incomplete_record(offset));
            }
            let mut header_bytes = [0_u8; HEADER_SIZE];
            reader.read_exact(&mut header_bytes)?;
            let header = Header::parse(&header_bytes)?;
            let record_len = header.record_len();
            if total - offset < record_len {
                return Err(incomplete_record(offset));
            }
            if header.operation == Operation::Batch {
                let updates = record::batch::stream::read::<D>(
                    &mut reader,
                    &header_bytes,
                    &header,
                    offset,
                    |_| {},
                    &mut admit,
                )?;
                for update in updates {
                    visit(Cow::Owned(update.key), update.location)?;
                }
            } else {
                let key = &mut key_buffer[..header.key_len];
                reader.read_exact(key)?;
                let mut record_hasher = crc32fast::Hasher::new();
                record_hasher.update(&header_bytes);
                record_hasher.update(key);
                let mut value_hasher = D::default();
                reader.read_with(header.value_len, |chunk| {
                    record_hasher.update(chunk);
                    value_hasher.update_value(chunk);
                })?;
                let mut checksum = [0_u8; 4];
                reader.read_exact(&mut checksum)?;
                if record_hasher.finalize() != u32::from_le_bytes(checksum) {
                    return Err(record::invalid_data("record checksum mismatch"));
                }
                admit(1)?;
                let location = if header.operation == Operation::Put {
                    Some(StreamValue {
                        offset: offset + HEADER_SIZE as u64 + header.key_len as u64,
                        length: header.value_len,
                        digest: value_hasher.finish(),
                    })
                } else {
                    None
                };
                visit(Cow::Borrowed(key), location)?;
            }
            offset += record_len;
            debug_assert_eq!(reader.position(), offset);
            if boundary == Some(offset) {
                saw_boundary = true;
            }
        }
        if !saw_boundary {
            return Err(record::invalid_data(
                "log does not contain its acknowledged commit boundary",
            ));
        }
        Ok(())
    }
}

fn add_recovery_key_bytes(current: usize, additional: usize, max: usize) -> io::Result<usize> {
    current
        .checked_add(additional)
        .filter(|bytes| *bytes <= max)
        .ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::InvalidInput,
                "recovery live key byte limit would be exceeded",
            )
        })
}

// A witnessed identity check reads the magic and then the complete header.
pub(crate) const WITNESSED_IDENTITY_READ_BYTES: u64 =
    (witness::LOG_MAGIC.len() + LOG_HEADER_SIZE) as u64;

pub(crate) fn log_identity(file: &dyn LogIo) -> io::Result<(Option<LogId>, bool)> {
    if file.len()? < witness::LOG_MAGIC.len() as u64 {
        return Ok((None, false));
    }
    let mut magic = [0_u8; witness::LOG_MAGIC.len()];
    file.read_exact_at(&mut magic, 0)?;
    #[cfg(feature = "encrypted-backup")]
    if &magic == crate::encrypted_log_io::MAGIC {
        return Err(record::invalid_data(
            "native encrypted log requires its store key",
        ));
    }
    let metadata = &magic == metadata_witness::MAGIC;
    if &magic != witness::LOG_MAGIC && !metadata {
        return Ok((None, false));
    }
    if file.len()? < LOG_HEADER_SIZE as u64 {
        return Err(record::invalid_data("incomplete versioned log header"));
    }
    let mut header = [0_u8; LOG_HEADER_SIZE];
    file.read_exact_at(&mut header, 0)?;
    let id = if metadata {
        metadata_witness::parse_header(&header)?
    } else {
        witness::parse_header(&header)?
    };
    Ok((Some(id), metadata))
}

/// Truncates an incomplete final record that starts at or after the
/// witnessed commit boundary, and returns the number of bytes removed, or
/// `None` when the log does not end inside such a record.
///
/// Every acknowledged write is covered by the witness, so bytes at or after
/// its boundary were never acknowledged and removing them loses nothing
/// acknowledged. Complete records after the boundary are kept for the next
/// open to verify and adopt. The walk trusts only checksummed record
/// headers; an invalid header is an error and nothing is changed. Logs
/// without a witness have no trustworthy boundary and are refused. The
/// caller must hold the store lock.
pub(crate) fn discard_incomplete_tail(path: &Path) -> io::Result<Option<u64>> {
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .open(path.join("records.log"))?;
    let (id, metadata) = log_identity(&file)?;
    let Some(id) = id else {
        return Err(record::invalid_data(
            "log has no commit witness, so its committed boundary is unknown; nothing was changed",
        ));
    };
    let boundary = if metadata {
        metadata_witness::open(file.try_clone()?, id)?.1
    } else {
        Witness::open_readonly(path, id)?.1
    };
    let total = file.len()?;
    if boundary > total {
        return Err(record::invalid_data(
            "commit witness is beyond the end of the log; nothing was changed",
        ));
    }
    let mut offset = boundary;
    while offset < total {
        let remaining = total - offset;
        if remaining < HEADER_SIZE as u64 {
            break;
        }
        let mut header = [0_u8; HEADER_SIZE];
        file.read_exact_at(&mut header, offset)?;
        let record_len = Header::parse(&header)?.record_len();
        if remaining < record_len {
            break;
        }
        offset += record_len;
    }
    if offset == total {
        return Ok(None);
    }
    file.set_len(offset)?;
    file.sync_all()?;
    Ok(Some(total - offset))
}

fn incomplete_record(offset: u64) -> io::Error {
    record::invalid_data(&format!(
        "incomplete log record at byte {offset}; store was not modified"
    ))
}

#[cfg(test)]
#[path = "log_tests.rs"]
mod tests;
