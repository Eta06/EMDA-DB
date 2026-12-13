//! Explicit, verified index checkpoints. The log remains the source of truth.

use crate::backup;
use crate::checkpoint_view::{CheckpointViewLimits, MAX_CHECKPOINT_VIEW_BLOCK_BYTES};
use crate::log::{LiveIndex, LiveKey};
use crate::log::{Log, ValueLocation};
use crate::record;
use crate::recovery::PositionalReader;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs::File;
use std::io::{self, BufReader, BufWriter, Read, Write};
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};

#[cfg(feature = "encrypted-backup")]
use crate::{encrypted_log_io::EncryptedLogIo, log_io::LogIo};

const MAGIC: &[u8; 8] = b"EMDAIDX1";
/// Experimental format with small values stored inline in their entries
/// (economy profile, opt-in). Older readers refuse it as an unknown version.
const MAGIC_INLINE: &[u8; 8] = b"EMDAIDX2";
/// In `EMDAIDX2`, set in an entry's value length when its value bytes follow
/// the entry's fixed fields. Value lengths are at most 16 MiB, so the bit is
/// never part of a length.
const INLINE_FLAG: u32 = 1 << 31;
/// Format limit, independent of the current writer's threshold.
pub(crate) const MAX_INLINE_VALUE_BYTES: usize = 1024;

pub(crate) fn decode_value_length(raw: u32) -> io::Result<(usize, bool)> {
    let inline = raw & INLINE_FLAG != 0;
    let length = (raw & !INLINE_FLAG) as usize;
    if inline && length > MAX_INLINE_VALUE_BYTES {
        return Err(record::invalid_data(
            "checkpoint inline value exceeds format limit",
        ));
    }
    Ok((length, inline))
}

/// Values of at most this many bytes are stored inline when a writer opts
/// in. Experimental `EMDA_PROBE_INLINE_VALUE_BYTES` (0 to 1,024) changes it.
pub(crate) fn inline_threshold() -> usize {
    static THRESHOLD: std::sync::OnceLock<usize> = std::sync::OnceLock::new();
    *THRESHOLD.get_or_init(|| {
        std::env::var("EMDA_PROBE_INLINE_VALUE_BYTES")
            .ok()
            .and_then(|value| value.parse().ok())
            .filter(|bytes| *bytes <= MAX_INLINE_VALUE_BYTES)
            .unwrap_or(64)
    })
}
pub(crate) const HEADER_BYTES: u64 = 68;
const DIGEST_BYTES: u64 = 32;
pub(crate) const ENTRY_FIXED_BYTES: u64 = 18;

/// Exact length of a checkpoint file holding `count` entries whose keys
/// total `key_bytes` bytes, as charged during streaming creation.
pub(crate) fn file_bytes(count: u64, key_bytes: u64) -> Option<u64> {
    count
        .checked_mul(ENTRY_FIXED_BYTES)?
        .checked_add(key_bytes)?
        .checked_add(HEADER_BYTES + DIGEST_BYTES)
}
const MIN_ENTRY_BYTES: u64 = ENTRY_FIXED_BYTES + 1;
const CHUNK: usize = 64 * 1024;
// Bump this when a checkpoint can cover a log record version that an older
// checkpoint reader does not understand. Unknown versions must fail closed.
const RECORD_CODEC_VERSION: u32 = 2;

pub(crate) struct Loaded {
    pub(crate) prefix: u64,
    pub(crate) index: LiveIndex,
    pub(crate) peak: usize,
    pub(crate) log_hasher: Sha256,
}

pub(crate) struct VerifiedCheckpoint {
    pub(crate) prefix: u64,
    pub(crate) peak: usize,
    pub(crate) log_digest: [u8; 32],
    pub(crate) key_bytes: u64,
    pub(crate) file_bytes: u64,
    count: u64,
}

pub(crate) struct VerifiedLog {
    length: u64,
    digest: [u8; 32],
    // A checkpoint of a prefix of a log that may already be longer, such as
    // a delta-run fold; the length checks then require only the prefix.
    prefix_of_longer_log: bool,
}

impl VerifiedLog {
    /// Bind publication to bytes already validated by the caller's replay.
    pub(crate) fn from_replay(length: u64, hasher: Sha256) -> Self {
        Self {
            length,
            digest: hasher.finalize().into(),
            prefix_of_longer_log: false,
        }
    }

    /// Bind publication to the verified prefix `[0, length)` of a log that
    /// may continue past it.
    pub(crate) fn prefix_from_replay(length: u64, hasher: Sha256) -> Self {
        Self {
            prefix_of_longer_log: true,
            ..Self::from_replay(length, hasher)
        }
    }

    pub(crate) fn verify_current_bytes(&self, log: &Log) -> io::Result<()> {
        check_checkpoint_length(log, self.length)?;
        if hash_log_prefix(log, self.length)?.finalize().as_slice() != self.digest {
            return Err(record::invalid_data(
                "log bytes changed after verified replay",
            ));
        }
        check_checkpoint_length(log, self.length)
    }
}

pub(crate) struct StreamingOptions<'a> {
    pub(crate) limits: Option<CheckpointViewLimits>,
    pub(crate) tracker: Option<&'a crate::publication_outcome::Tracker>,
    pub(crate) verified_log: VerifiedLog,
    pub(crate) pending_tail: Option<PendingTail<'a>>,
    /// Experimental: write `EMDAIDX2` with values up to `inline_threshold`
    /// inline. Every inline value is checked against the log before
    /// publication.
    pub(crate) inline_values: bool,
}

/// A complete replayed tail to adopt only after staged checkpoint verification.
pub(crate) struct PendingTail<'a> {
    pub(crate) witness_boundary: u64,
    pub(crate) check_before_adoption: &'a dyn Fn() -> io::Result<()>,
    pub(crate) adoption_tracker: Option<&'a crate::publication_outcome::TailAdoptionTracker>,
}

pub(crate) fn hash_log_prefix(log: &Log, length: u64) -> io::Result<Sha256> {
    if length > log.len()? {
        return Err(record::invalid_data("checkpoint prefix exceeds log"));
    }
    let mut hasher = Sha256::new();
    read_log_range(log, 0, length, |bytes| hasher.update(bytes))?;
    Ok(hasher)
}

// Callers hold the writer gate until every charged pass is complete.
pub(crate) fn check_log_scan_limit(
    log: &Log,
    passes: u64,
    limit: Option<u64>,
    message: &'static str,
) -> io::Result<()> {
    if let Some(limit) = limit {
        if log
            .len()?
            .checked_mul(passes)
            .is_none_or(|bytes| bytes > limit)
        {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, message));
        }
    }
    Ok(())
}

// Hash the new checkpoint's complete log from the same reads that check the
// trusted base prefix and the exact suffix bytes consumed by replay.
pub(crate) fn bind_replayed_log(
    log: &Log,
    prefix: u64,
    end: u64,
    prefix_digest: &[u8; 32],
    suffix_digest: &[u8; 32],
) -> io::Result<VerifiedLog> {
    if prefix > end || log.len()? != end {
        return Err(record::invalid_data(
            "checkpoint log length changed during replay",
        ));
    }
    let mut log_hash = Sha256::new();
    read_log_range(log, 0, prefix, |bytes| log_hash.update(bytes))?;
    if log_hash.clone().finalize().as_slice() != prefix_digest {
        return Err(record::invalid_data("checkpoint does not match log prefix"));
    }
    let mut suffix_hash = Sha256::new();
    read_log_range(log, prefix, end, |bytes| {
        log_hash.update(bytes);
        suffix_hash.update(bytes);
    })?;
    if suffix_hash.finalize().as_slice() != suffix_digest {
        return Err(record::invalid_data(
            "checkpoint log suffix changed during replay",
        ));
    }
    Ok(VerifiedLog::from_replay(end, log_hash))
}

fn read_log_range(
    log: &Log,
    mut offset: u64,
    end: u64,
    mut consume: impl FnMut(&[u8]),
) -> io::Result<()> {
    let mut bytes = [0_u8; CHUNK];
    while offset < end {
        let count = (end - offset).min(CHUNK as u64) as usize;
        log.read_bytes(&mut bytes[..count], offset)?;
        consume(&bytes[..count]);
        offset += count as u64;
    }
    Ok(())
}

fn write_checked(writer: &mut impl Write, digest: &mut Sha256, bytes: &[u8]) -> io::Result<()> {
    writer.write_all(bytes)?;
    digest.update(bytes);
    Ok(())
}

fn read_checked(reader: &mut impl Read, digest: &mut Sha256, bytes: &mut [u8]) -> io::Result<()> {
    reader.read_exact(bytes)?;
    digest.update(&*bytes);
    Ok(())
}

pub(crate) fn create_with_sync(
    log: &Log,
    index: &LiveIndex,
    destination: &Path,
    sync_parent: impl FnOnce(&Path) -> io::Result<()>,
) -> io::Result<[u8; 32]> {
    create_with_hooks(log, index, destination, sync_parent, || Ok(()))
}

/// Writes and verifies a checkpoint from a previously validated ordered
/// index stream. The caller must hold the writer barrier and verify that the
/// stream matches a trusted base plus the complete witnessed suffix first.
#[cfg(test)]
pub(crate) fn create_streaming_with_sync(
    log: &Log,
    count: u64,
    peak: usize,
    destination: &Path,
    entries: impl FnMut(&mut dyn FnMut(&[u8], ValueLocation) -> io::Result<()>) -> io::Result<()>,
    sync_parent: impl FnOnce(&Path) -> io::Result<()>,
    limits: Option<CheckpointViewLimits>,
) -> io::Result<[u8; 32]> {
    let length = log.len()?;
    create_streaming_tracked(
        log,
        count,
        peak,
        destination,
        entries,
        sync_parent,
        StreamingOptions {
            limits,
            tracker: None,
            verified_log: VerifiedLog::from_replay(length, hash_log_prefix(log, length)?),
            pending_tail: None,
            inline_values: false,
        },
    )
}

pub(crate) fn create_streaming_tracked(
    log: &Log,
    count: u64,
    peak: usize,
    destination: &Path,
    mut entries: impl FnMut(&mut dyn FnMut(&[u8], ValueLocation) -> io::Result<()>) -> io::Result<()>,
    sync_parent: impl FnOnce(&Path) -> io::Result<()>,
    options: StreamingOptions<'_>,
) -> io::Result<[u8; 32]> {
    create_streaming_tracked_inline(
        log,
        count,
        peak,
        destination,
        |emit: &mut InlineEmit<'_>| entries(&mut |key, location| emit(key, location, None)),
        sync_parent,
        options,
    )
}

/// Like `create_streaming_tracked`, with value bytes the caller already
/// holds for inline entries (used when `options.inline_values` is set).
pub(crate) fn create_streaming_tracked_inline(
    log: &Log,
    count: u64,
    peak: usize,
    destination: &Path,
    entries: impl FnMut(&mut InlineEmit<'_>) -> io::Result<()>,
    sync_parent: impl FnOnce(&Path) -> io::Result<()>,
    options: StreamingOptions<'_>,
) -> io::Result<[u8; 32]> {
    let tracker = options.tracker;
    let parent = backup::parent_directory(destination)?;
    create_streaming_in_directory(
        log,
        count,
        peak,
        (destination, parent, options),
        entries,
        sync_parent,
        || {
            if let Some(tracker) = tracker {
                tracker.begin_publication();
            }
            Ok(())
        },
    )
}

#[cfg(test)]
pub(crate) fn create_streaming_with_hooks(
    log: &Log,
    count: u64,
    peak: usize,
    target: (&Path, VerifiedLog),
    mut entries: impl FnMut(&mut dyn FnMut(&[u8], ValueLocation) -> io::Result<()>) -> io::Result<()>,
    sync_parent: impl FnOnce(&Path) -> io::Result<()>,
    before_publish: impl FnOnce() -> io::Result<()>,
) -> io::Result<[u8; 32]> {
    let (destination, verified_log) = target;
    let parent = backup::parent_directory(destination)?;
    create_streaming_in_directory(
        log,
        count,
        peak,
        (
            destination,
            parent,
            StreamingOptions {
                limits: None,
                tracker: None,
                verified_log,
                pending_tail: None,
                inline_values: false,
            },
        ),
        |emit: &mut InlineEmit<'_>| entries(&mut |key, location| emit(key, location, None)),
        sync_parent,
        before_publish,
    )
}

// The outer compaction stage already owns this private directory; public
// destination checks intentionally reject paths inside the reserved namespace.
pub(crate) fn create_streaming_in_private_stage(
    log: &Log,
    count: u64,
    peak: usize,
    directory: &Path,
    options: StreamingOptions<'_>,
    mut entries: impl FnMut(&mut dyn FnMut(&[u8], ValueLocation) -> io::Result<()>) -> io::Result<()>,
) -> io::Result<[u8; 32]> {
    let destination = directory.join(crate::store::COMPACTED_CHECKPOINT_FILE);
    create_streaming_in_directory(
        log,
        count,
        peak,
        (&destination, directory, options),
        |emit: &mut InlineEmit<'_>| entries(&mut |key, location| emit(key, location, None)),
        |parent| File::open(parent)?.sync_all(),
        || Ok(()),
    )
}

pub(crate) fn require_available_destination(destination: &Path) -> io::Result<()> {
    match std::fs::symlink_metadata(destination) {
        Ok(_) => Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            "checkpoint destination already exists",
        )),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error),
    }
}

/// Emits one checkpoint entry: key, location and, when known, the value
/// bytes for an inline entry.
pub(crate) type InlineEmit<'a> =
    dyn FnMut(&[u8], ValueLocation, Option<&[u8]>) -> io::Result<()> + 'a;

/// Matches inline values with the log in bounded batches, each read in
/// log order. A value that differs from the log record at its location is
/// an error; there is no fallback.
pub(crate) struct InlineAudit<'a> {
    log: &'a Log,
    batch: Vec<(ValueLocation, Vec<u8>)>,
    pub(crate) checked: u64,
}

const INLINE_AUDIT_BATCH: usize = 4096;

impl<'a> InlineAudit<'a> {
    pub(crate) fn new(log: &'a Log) -> Self {
        Self {
            log,
            batch: Vec::new(),
            checked: 0,
        }
    }

    pub(crate) fn push(&mut self, location: ValueLocation, bytes: &[u8]) -> io::Result<()> {
        self.batch.push((location, bytes.to_vec()));
        if self.batch.len() >= INLINE_AUDIT_BATCH {
            self.flush()?;
        }
        Ok(())
    }

    fn flush(&mut self) -> io::Result<()> {
        self.batch
            .sort_unstable_by_key(|(location, _)| location.offset);
        for (location, inline) in self.batch.drain(..) {
            if self.log.read(location)? != inline {
                return Err(record::invalid_data(
                    "inline checkpoint value does not match the log",
                ));
            }
            self.checked += 1;
        }
        Ok(())
    }

    pub(crate) fn finish(mut self) -> io::Result<u64> {
        self.flush()?;
        Ok(self.checked)
    }
}

fn create_streaming_in_directory(
    log: &Log,
    count: u64,
    peak: usize,
    paths: (&Path, &Path, StreamingOptions<'_>),
    mut entries: impl FnMut(&mut InlineEmit<'_>) -> io::Result<()>,
    sync_parent: impl FnOnce(&Path) -> io::Result<()>,
    before_publish: impl FnOnce() -> io::Result<()>,
) -> io::Result<[u8; 32]> {
    let (destination, parent, options) = paths;
    let inline_values = options.inline_values;
    let threshold = inline_threshold();
    if log.is_legacy() {
        return Err(io::Error::new(
            io::ErrorKind::Unsupported,
            "checkpoint requires a witnessed store",
        ));
    }
    let peak = u64::try_from(peak).map_err(|_| io::Error::other("index peak overflow"))?;
    if peak < count {
        return Err(record::invalid_data(
            "checkpoint peak is below its key count",
        ));
    }
    let limits = options.limits.unwrap_or_default();
    limits.validate()?;
    if let Some(tail) = &options.pending_tail {
        log.verify_witness_at(tail.witness_boundary)?;
    } else if !options.verified_log.prefix_of_longer_log {
        // A prefix of a longer log is checked by its caller under the gate.
        log.verify_witness()?;
    }
    let mut checkpoint_bytes = HEADER_BYTES + DIGEST_BYTES;
    admit_streaming_size(count, count, limits)?;
    let VerifiedLog {
        length: prefix,
        digest: log_digest,
        prefix_of_longer_log,
    } = options.verified_log;
    let check_length = |log: &Log| {
        if prefix_of_longer_log {
            if log.len()? < prefix {
                return Err(record::invalid_data("checkpoint prefix exceeds log"));
            }
            Ok(())
        } else {
            check_checkpoint_length(log, prefix)
        }
    };
    check_length(log)?;
    let (mut staging, mut temp) = crate::staging::Stage::file(parent)?;
    let checkpoint_digest: [u8; 32];
    {
        let mut out = BufWriter::new(&mut temp);
        let mut digest = Sha256::new();
        let magic = if inline_values { MAGIC_INLINE } else { MAGIC };
        write_checked(&mut out, &mut digest, magic)?;
        write_checked(&mut out, &mut digest, &prefix.to_le_bytes())?;
        write_checked(&mut out, &mut digest, &count.to_le_bytes())?;
        write_checked(&mut out, &mut digest, &peak.to_le_bytes())?;
        write_checked(&mut out, &mut digest, &RECORD_CODEC_VERSION.to_le_bytes())?;
        write_checked(&mut out, &mut digest, &log_digest)?;
        let mut previous = Vec::new();
        let mut seen = 0_u64;
        let mut blocks = 0_usize;
        let mut block_bytes = 0_usize;
        entries(&mut |key, location, known| {
            record::validate_key(key)?;
            if !previous.is_empty() && previous.as_slice() >= key {
                return Err(record::invalid_data(
                    "checkpoint stream is not strictly ordered",
                ));
            }
            previous.clear();
            previous.extend_from_slice(key);
            // Inline bytes come from the caller (an inline base entry) or
            // the log; either way they must match the entry's checksum, and
            // they are compared with the log again before publication.
            let inline = if inline_values && location.length() <= threshold {
                let bytes = match known {
                    Some(bytes) => {
                        if bytes.len() != location.length()
                            || crate::record::crc32_ieee(bytes) != location.checksum
                        {
                            return Err(record::invalid_data(
                                "inline value does not match its location",
                            ));
                        }
                        bytes.to_vec()
                    }
                    None => log.read(location)?,
                };
                Some(bytes)
            } else {
                None
            };
            let entry_bytes =
                key.len() + ENTRY_FIXED_BYTES as usize + inline.as_ref().map_or(0, Vec::len);
            checkpoint_bytes = checkpoint_bytes
                .checked_add(entry_bytes as u64)
                .ok_or_else(|| io::Error::other("checkpoint size overflow"))?;
            if checkpoint_bytes > limits.max_file_bytes {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidInput,
                    "checkpoint exceeds configured file size limit",
                ));
            }
            if block_bytes != 0 && block_bytes + entry_bytes > MAX_CHECKPOINT_VIEW_BLOCK_BYTES {
                block_bytes = 0;
            }
            if block_bytes == 0 {
                blocks += 1;
                if blocks > limits.max_blocks {
                    return Err(block_limit_error());
                }
            }
            block_bytes += entry_bytes;
            let key_len = u16::try_from(key.len())
                .map_err(|_| io::Error::other("index key too long"))?
                .to_le_bytes();
            let value_len = u32::try_from(location.length())
                .map_err(|_| io::Error::other("index value too large"))?
                | if inline.is_some() { INLINE_FLAG } else { 0 };
            let mut tail = [0_u8; 16];
            tail[..8].copy_from_slice(&location.offset.to_le_bytes());
            tail[8..12].copy_from_slice(&value_len.to_le_bytes());
            tail[12..].copy_from_slice(&location.checksum.to_le_bytes());
            for part in [
                &key_len[..],
                key,
                &tail[..],
                inline.as_deref().unwrap_or(&[]),
            ] {
                write_checked(&mut out, &mut digest, part)?;
            }
            seen = seen
                .checked_add(1)
                .ok_or_else(|| io::Error::other("index count overflow"))?;
            Ok(())
        })?;
        if seen != count {
            return Err(record::invalid_data("checkpoint stream count mismatch"));
        }
        checkpoint_digest = digest.finalize().into();
        out.write_all(&checkpoint_digest)?;
        out.flush()?;
    }
    temp.sync_all()?;
    // Readback compares the digest of the entire payload with the writer's
    // digest, including the declared count and every serialized entry, and
    // independently matches every inline value with the log.
    let mut audit = InlineAudit::new(log);
    let (verified, _) = visit_file(
        &temp,
        log,
        prefix,
        None,
        &checkpoint_digest,
        Some(limits.max_file_bytes),
        |_, _, _, _, location, inline| match inline {
            Some(bytes) => audit.push(location, bytes),
            None => Ok(()),
        },
    )?;
    audit.finish()?;
    if verified.prefix != prefix || verified.peak as u64 != peak || verified.count != count {
        return Err(record::invalid_data(
            "streamed checkpoint verification mismatch",
        ));
    }
    check_length(log)?;
    if let Some(tail) = options.pending_tail {
        log.verify_witness_at(tail.witness_boundary)?;
        #[cfg(test)]
        crate::test_support::pause_bounded_rebuild("checkpoint-verified")?;
        require_available_destination(destination)?;
        (tail.check_before_adoption)()?;
        log.sync_validated_boundary_tracked(prefix, tail.adoption_tracker)?;
        #[cfg(test)]
        crate::test_support::pause_bounded_rebuild("tail-adopted")?;
    }
    // A prefix of a longer log is checked against the witness by its
    // caller while writers are excluded; the log may grow meanwhile.
    if !prefix_of_longer_log {
        log.verify_witness()?;
    }
    before_publish()?;
    staging.publish(destination)?;
    sync_parent(parent).map_err(|error| {
        io::Error::new(
            error.kind(),
            format!("checkpoint may exist but directory synchronization failed: {error}"),
        )
    })?;
    staging.publication_synchronized();
    Ok(checkpoint_digest)
}

pub(crate) fn create_with_hooks(
    log: &Log,
    index: &LiveIndex,
    destination: &Path,
    sync_parent: impl FnOnce(&Path) -> io::Result<()>,
    before_publish: impl FnOnce() -> io::Result<()>,
) -> io::Result<[u8; 32]> {
    if log.is_legacy() {
        return Err(io::Error::new(
            io::ErrorKind::Unsupported,
            "checkpoint requires a witnessed store",
        ));
    }
    // This checks every historical record and confirms that the published live
    // index agrees with a complete replay before anything is written.
    let (peak, verified_log) = log.verify_checkpoint_index(index)?;
    let VerifiedLog {
        length: prefix,
        digest: log_digest,
        ..
    } = verified_log;
    let parent = backup::parent_directory(destination)?;
    let (mut staging, mut temp) = crate::staging::Stage::file(parent)?;
    let checkpoint_digest =
        write_index(BufWriter::new(&mut temp), index, peak, prefix, log_digest)?;
    temp.sync_all()?;
    // Both the live index and the staged checkpoint are strictly ordered.
    // Compare entries in place and let readback finish all digest checks
    // before reporting a mismatch.
    let mut expected = index.iter();
    let mut entries_match = true;
    let (verified, _) = visit_file(
        &temp,
        log,
        prefix,
        None,
        &checkpoint_digest,
        None,
        |_, _, key, _, location, _| {
            entries_match &= expected.next().is_some_and(|(live_key, live_location)| {
                live_key.as_ref() == key && *live_location == location
            });
            Ok(())
        },
    )?;
    if verified.prefix != prefix
        || verified.peak != peak
        || !entries_match
        || expected.next().is_some()
    {
        return Err(record::invalid_data("checkpoint verification mismatch"));
    }
    check_checkpoint_length(log, prefix)?;
    log.verify_witness()?;
    before_publish()?;
    staging.publish(destination)?;
    sync_parent(parent).map_err(|error| {
        io::Error::new(
            error.kind(),
            format!("checkpoint may exist but directory synchronization failed: {error}"),
        )
    })?;
    staging.publication_synchronized();
    Ok(checkpoint_digest)
}

fn write_index(
    mut out: impl Write,
    index: &LiveIndex,
    peak: usize,
    prefix: u64,
    log_digest: [u8; 32],
) -> io::Result<[u8; 32]> {
    let mut digest = Sha256::new();
    write_checked(&mut out, &mut digest, MAGIC)?;
    write_checked(&mut out, &mut digest, &prefix.to_le_bytes())?;
    let count = u64::try_from(index.len()).map_err(|_| io::Error::other("index count overflow"))?;
    write_checked(&mut out, &mut digest, &count.to_le_bytes())?;
    let peak = u64::try_from(peak).map_err(|_| io::Error::other("index peak overflow"))?;
    write_checked(&mut out, &mut digest, &peak.to_le_bytes())?;
    write_checked(&mut out, &mut digest, &RECORD_CODEC_VERSION.to_le_bytes())?;
    write_checked(&mut out, &mut digest, &log_digest)?;
    for (key, location) in index {
        record::validate_key(key)?;
        let key_len =
            u16::try_from(key.len()).map_err(|_| io::Error::other("index key too long"))?;
        let value_len = u32::try_from(location.length())
            .map_err(|_| io::Error::other("index value too large"))?;
        write_checked(&mut out, &mut digest, &key_len.to_le_bytes())?;
        write_checked(&mut out, &mut digest, key)?;
        write_checked(&mut out, &mut digest, &location.offset.to_le_bytes())?;
        write_checked(&mut out, &mut digest, &value_len.to_le_bytes())?;
        write_checked(&mut out, &mut digest, &location.checksum.to_le_bytes())?;
    }
    let checkpoint_digest: [u8; 32] = digest.finalize().into();
    out.write_all(&checkpoint_digest)?;
    out.flush()?;
    Ok(checkpoint_digest)
}

#[cfg(feature = "encrypted-backup")]
pub(crate) fn create_encrypted(
    log: &Log,
    index: &LiveIndex,
    destination: &Path,
    key: &[u8; 32],
    tracker: &crate::publication_outcome::Tracker,
) -> io::Result<[u8; 32]> {
    if log.is_legacy() {
        return Err(io::Error::new(
            io::ErrorKind::Unsupported,
            "checkpoint requires a witnessed store",
        ));
    }
    let (peak, verified_log) = log.verify_checkpoint_index(index)?;
    let prefix = verified_log.length;
    let parent = backup::available_parent_directory(destination)?;
    let (mut stage, file) = crate::staging::Stage::file(parent)?;
    let encrypted = EncryptedLogIo::checkpoint(file, true, key)?;
    let digest = write_index(
        BufWriter::with_capacity(CHUNK, EncryptedWriter(&encrypted)),
        index,
        peak,
        prefix,
        verified_log.digest,
    )?;
    encrypted.sync_data()?;
    let mut expected = index.iter();
    let verified = visit_index_reader(
        encrypted_reader(&encrypted)?,
        encrypted.len()?,
        log.len()?,
        prefix,
        &digest,
        IndexAdmission::default(),
        |_, _, key, _, location, _, _| {
            if expected.next().is_none_or(|(live_key, live_location)| {
                live_key.as_ref() != key || *live_location != location
            }) {
                return Err(record::invalid_data("encrypted checkpoint index changed"));
            }
            Ok(())
        },
    )?;
    if verified.prefix != prefix || verified.peak != peak || expected.next().is_some() {
        return Err(record::invalid_data(
            "encrypted checkpoint verification mismatch",
        ));
    }
    verify_log_prefix(log, &verified)?;
    check_checkpoint_length(log, prefix)?;
    log.verify_witness()?;
    tracker.begin_publication();
    stage.publish(destination)?;
    crate::directory::sync_existing(parent)?;
    stage.publication_synchronized();
    Ok(digest)
}

#[cfg(feature = "encrypted-backup")]
pub(crate) fn load_encrypted(
    path: &Path,
    log: &Log,
    witness_boundary: u64,
    max_live_keys: Option<usize>,
    digest: &[u8; 32],
    key: &[u8; 32],
) -> io::Result<Loaded> {
    let encrypted = EncryptedLogIo::checkpoint(open_index_file(path)?, false, key)?;
    let mut index = BTreeMap::new();
    let verified = visit_index_reader(
        encrypted_reader(&encrypted)?,
        encrypted.len()?,
        log.len()?,
        witness_boundary,
        digest,
        IndexAdmission {
            max_live_keys,
            ..Default::default()
        },
        |_, _, key, _, location, _, _| {
            index.insert(LiveKey::from(key), location);
            Ok(())
        },
    )?;
    let log_hasher = verify_log_prefix(log, &verified)?;
    Ok(Loaded {
        prefix: verified.prefix,
        index,
        peak: verified.peak,
        log_hasher,
    })
}

#[cfg(feature = "encrypted-backup")]
struct EncryptedWriter<'a>(&'a EncryptedLogIo);

#[cfg(feature = "encrypted-backup")]
impl Write for EncryptedWriter<'_> {
    fn write(&mut self, data: &[u8]) -> io::Result<usize> {
        self.0.append_all(data)?;
        Ok(data.len())
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

#[cfg(feature = "encrypted-backup")]
fn encrypted_reader(file: &EncryptedLogIo) -> io::Result<impl Read + '_> {
    let length = file.len()?;
    Ok(BufReader::with_capacity(
        CHUNK,
        EncryptedReader {
            file,
            length,
            offset: 0,
        },
    ))
}

#[cfg(feature = "encrypted-backup")]
struct EncryptedReader<'a> {
    file: &'a EncryptedLogIo,
    length: u64,
    offset: u64,
}

#[cfg(feature = "encrypted-backup")]
impl Read for EncryptedReader<'_> {
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        let count = (self.length - self.offset).min(buffer.len() as u64) as usize;
        self.file.read_exact_at(&mut buffer[..count], self.offset)?;
        self.offset += count as u64;
        Ok(count)
    }
}

fn check_checkpoint_length(log: &Log, prefix: u64) -> io::Result<()> {
    if log.len()? != prefix {
        return Err(record::invalid_data(
            "verified checkpoint log length changed",
        ));
    }
    Ok(())
}

pub(crate) fn load(
    path: &Path,
    log: &Log,
    witness_boundary: u64,
    max_live_keys: Option<usize>,
    trusted_digest: &[u8; 32],
) -> io::Result<Loaded> {
    let file = open_index_file(path)?;
    load_file(&file, log, witness_boundary, max_live_keys, trusted_digest)
}

pub(crate) fn open_index_file(path: &Path) -> io::Result<File> {
    crate::directory::open_regular_readonly(path, "checkpoint is not a regular file")
}

/// Recheck the published checkpoint and source while the rebuild holds the
/// store lock. The selector does not need a lookup index for this pass.
pub(crate) fn verify_published_rebuild(
    store: &Path,
    checkpoint: &Path,
    digest: &[u8; 32],
    limits: crate::CheckpointViewLimits,
    expected_log_length: u64,
) -> io::Result<()> {
    limits.validate()?;
    let (log, boundary) = Log::open_checkpoint_view(store)?;
    // Source drift already invalidates the published checkpoint. Reject it
    // before reading the checkpoint or spending the final log scan.
    check_checkpoint_length(&log, expected_log_length)?;
    if boundary != expected_log_length {
        return Err(record::invalid_data(
            "checkpoint boundary is outside the witnessed log",
        ));
    }
    let file = open_index_file(checkpoint)?;
    let mut blocks_left = limits.max_blocks;
    let mut block_room = 0;
    let verified = visit_index_file(
        &file,
        expected_log_length,
        boundary,
        digest,
        IndexAdmission {
            max_file_bytes: Some(limits.max_file_bytes),
            max_view_blocks: Some(limits.max_blocks),
            ..IndexAdmission::default()
        },
        |_, _, key, _, _, _, _| {
            let size = ENTRY_FIXED_BYTES as usize + key.len();
            if size > block_room {
                blocks_left = blocks_left.checked_sub(1).ok_or_else(block_limit_error)?;
                block_room = MAX_CHECKPOINT_VIEW_BLOCK_BYTES;
            }
            block_room -= size;
            Ok(())
        },
    )?;
    if verified.prefix != expected_log_length {
        return Err(record::invalid_data(
            "rebuilt checkpoint does not cover the expected log length",
        ));
    }
    check_checkpoint_length(&log, expected_log_length)?;
    verify_log_prefix(&log, &verified)?;
    check_checkpoint_length(&log, expected_log_length)?;
    log.verify_witness_at(expected_log_length)
}

fn load_file(
    file: &File,
    log: &Log,
    witness_boundary: u64,
    max_live_keys: Option<usize>,
    trusted_digest: &[u8; 32],
) -> io::Result<Loaded> {
    let mut index = BTreeMap::new();
    let (verified, log_hasher) = visit_file(
        file,
        log,
        witness_boundary,
        max_live_keys,
        trusted_digest,
        None,
        |_, _, key, _, location, _| {
            index.insert(LiveKey::from(key), location);
            Ok(())
        },
    )?;
    Ok(Loaded {
        prefix: verified.prefix,
        index,
        peak: verified.peak,
        log_hasher,
    })
}

// The visitor receives untrusted entries before the entire file and log hash
// are verified. Its results must remain private until this function succeeds.
pub(crate) fn visit_file(
    file: &File,
    log: &Log,
    witness_boundary: u64,
    max_live_keys: Option<usize>,
    trusted_digest: &[u8; 32],
    max_file_bytes: Option<u64>,
    mut visit: impl FnMut(
        u64,
        &[u8; 2],
        &[u8],
        &[u8; 16],
        ValueLocation,
        Option<&[u8]>,
    ) -> io::Result<()>,
) -> io::Result<(VerifiedCheckpoint, Sha256)> {
    let verified = visit_index_file(
        file,
        log.len()?,
        witness_boundary,
        trusted_digest,
        IndexAdmission {
            max_live_keys,
            max_file_bytes,
            ..IndexAdmission::default()
        },
        |offset, len, key, tail, location, inline, _| {
            visit(offset, len, key, tail, location, inline)
        },
    )?;
    let hasher = verify_log_prefix(log, &verified)?;
    Ok((verified, hasher))
}

/// [`verify_log_prefix`] for a reopen of a fixed prefix: with the opt-in
/// probe, the bytes are read through a separate no-reuse descriptor of the
/// same file. Any read error, short read or mismatch fails as before.
/// The flag records whether any aligned prefix bytes used direct reads.
pub(crate) fn verify_fixed_log_prefix(
    log: &Log,
    verified: &VerifiedCheckpoint,
) -> io::Result<(Sha256, bool)> {
    if let Some(direct) = log.direct_verification_reader()? {
        if verified.prefix > log.len()? {
            return Err(record::invalid_data("checkpoint prefix exceeds log"));
        }
        return verify_prefix_direct(log, &direct, verified.prefix, &verified.log_digest)
            .map(|hash| (hash, direct.aligned_end(verified.prefix) > 0));
    }
    let Some(reader) = log.verification_reader()? else {
        return verify_log_prefix(log, verified).map(|hash| (hash, false));
    };
    if verified.prefix > log.len()? {
        return Err(record::invalid_data("checkpoint prefix exceeds log"));
    }
    verify_prefix_through(&reader, verified.prefix, &verified.log_digest).map(|hash| (hash, false))
}

// The aligned part through O_DIRECT, the unaligned tail through the log.
fn verify_prefix_direct(
    log: &Log,
    direct: &crate::log_io::DirectReader,
    prefix: u64,
    digest: &[u8; 32],
) -> io::Result<Sha256> {
    let mut hasher = Sha256::new();
    direct.scan(prefix, |bytes| hasher.update(bytes))?;
    read_log_range(log, direct.aligned_end(prefix), prefix, |bytes| {
        hasher.update(bytes)
    })?;
    if hasher.clone().finalize().as_slice() != digest {
        return Err(record::invalid_data("checkpoint does not match log prefix"));
    }
    Ok(hasher)
}

fn verify_prefix_through(reader: &File, prefix: u64, digest: &[u8; 32]) -> io::Result<Sha256> {
    let mut hasher = Sha256::new();
    let mut bytes = vec![0_u8; CHUNK];
    let mut offset = 0;
    while offset < prefix {
        let count = (prefix - offset).min(CHUNK as u64) as usize;
        std::os::unix::fs::FileExt::read_exact_at(reader, &mut bytes[..count], offset)?;
        hasher.update(&bytes[..count]);
        offset += count as u64;
    }
    if hasher.clone().finalize().as_slice() != digest {
        return Err(record::invalid_data("checkpoint does not match log prefix"));
    }
    Ok(hasher)
}

#[cfg(all(test, target_os = "linux"))]
mod noreuse_tests {
    use super::*;
    use crate::log_io::LogIo;

    #[test]
    fn the_noreuse_reader_hashes_the_same_file_and_fails_like_the_log_path() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("log");
        let bytes: Vec<u8> = (0..300_000_u32).map(|i| (i * 7) as u8).collect();
        std::fs::write(&path, &bytes).unwrap();
        let file = File::options().read(true).write(true).open(&path).unwrap();
        let reader = file
            .verification_reader()
            .unwrap()
            .expect("Linux has /proc");
        let digest: [u8; 32] = Sha256::digest(&bytes[..200_001]).into();
        let hasher = verify_prefix_through(&reader, 200_001, &digest).unwrap();
        assert_eq!(<[u8; 32]>::from(hasher.finalize()), digest);
        // A damaged byte through the log's own descriptor is seen.
        std::os::unix::fs::FileExt::write_all_at(&file, &[bytes[9] ^ 1], 9).unwrap();
        assert_eq!(
            verify_prefix_through(&reader, 200_001, &digest)
                .unwrap_err()
                .kind(),
            io::ErrorKind::InvalidData
        );
        // A prefix past the end is a short read, never a success.
        assert!(verify_prefix_through(&reader, 400_000, &digest).is_err());
    }

    // On the crate's own file system (tmpfs may refuse O_DIRECT).
    #[test]
    fn the_direct_reader_covers_the_aligned_prefix_and_sees_damage_and_shrinking() {
        let dir = tempfile::tempdir_in(env!("CARGO_MANIFEST_DIR")).unwrap();
        let path = dir.path().join("log");
        let bytes: Vec<u8> = (0..3_000_001_u32).map(|i| (i * 13 + 5) as u8).collect();
        std::fs::write(&path, &bytes).unwrap();
        let file = File::options().read(true).write(true).open(&path).unwrap();
        let Some(direct) = file.direct_verification_reader().unwrap() else {
            eprintln!("O_DIRECT unsupported here; nothing to check");
            return;
        };
        let hash = |direct: &crate::log_io::DirectReader, prefix: u64| -> io::Result<[u8; 32]> {
            let mut hasher = Sha256::new();
            direct.scan(prefix, |chunk| hasher.update(chunk))?;
            let tail = direct.aligned_end(prefix) as usize..prefix as usize;
            hasher.update(&std::fs::read(&path)?[tail]);
            Ok(hasher.finalize().into())
        };
        // Past one chunk, and not aligned.
        let prefix = 2_500_003;
        assert!(direct.aligned_end(prefix) < prefix);
        let digest: [u8; 32] = Sha256::digest(&bytes[..prefix as usize]).into();
        assert_eq!(hash(&direct, prefix).unwrap(), digest);
        // A write through the log's own descriptor is seen by direct reads.
        std::os::unix::fs::FileExt::write_all_at(&file, &[bytes[4_096] ^ 1], 4_096).unwrap();
        assert_ne!(hash(&direct, prefix).unwrap(), digest);
        // A file shorter than the prefix is a short read, never a success.
        file.set_len(1 << 20).unwrap();
        assert_eq!(
            direct.scan(prefix, |_| {}).unwrap_err().kind(),
            io::ErrorKind::UnexpectedEof
        );
    }
}

pub(crate) fn verify_log_prefix(log: &Log, verified: &VerifiedCheckpoint) -> io::Result<Sha256> {
    let hasher = hash_log_prefix(log, verified.prefix)?;
    if hasher.clone().finalize().as_slice() != verified.log_digest {
        return Err(record::invalid_data("checkpoint does not match log prefix"));
    }
    Ok(hasher)
}

// Hashes the covered prefix and compares it with the checkpoint's digest.
pub(crate) fn verify_prefix_digest(log: &Log, prefix: u64, digest: &[u8; 32]) -> io::Result<()> {
    if hash_log_prefix(log, prefix)?.finalize().as_slice() != digest {
        return Err(record::invalid_data("checkpoint does not match log prefix"));
    }
    Ok(())
}

pub(crate) fn checked_tail_bytes(length: u64, prefix: u64, limit: u64) -> io::Result<u64> {
    let tail_bytes = length
        .checked_sub(prefix)
        .ok_or_else(|| record::invalid_data("checkpoint is beyond the witnessed boundary"))?;
    if tail_bytes > limit {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "recovered view suffix byte limit exceeded",
        ));
    }
    Ok(tail_bytes)
}

#[derive(Clone, Copy, Default)]
pub(crate) struct RecoveryScanLimits {
    pub(crate) log_bytes: Option<u64>,
    pub(crate) total_bytes: Option<u64>,
    pub(crate) prefix_only: bool,
    // A writable open that defers hashing the covered prefix reads only the
    // suffix, unless a pending tail requires the full hash for adoption.
    pub(crate) defer_prefix: bool,
}

impl RecoveryScanLimits {
    fn admit_total(self, checkpoint: u64, log: Option<u64>) -> io::Result<()> {
        if let Some(limit) = self.total_bytes {
            if log
                .and_then(|log| checkpoint.checked_add(log))
                .is_none_or(|bytes| bytes > limit)
            {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidInput,
                    "checkpoint total recovery scan byte limit exceeded",
                ));
            }
        }
        Ok(())
    }

    pub(crate) fn admit(
        self,
        length: u64,
        prefix: u64,
        witnessed_boundary: u64,
        checkpoint: u64,
    ) -> io::Result<()> {
        let log = if self.prefix_only {
            Some(prefix)
        } else if length > witnessed_boundary {
            length.checked_add(length - prefix)
        } else if self.defer_prefix {
            length.checked_sub(prefix)
        } else {
            Some(length)
        };
        if self
            .log_bytes
            .is_some_and(|limit| log.is_none_or(|bytes| bytes > limit))
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "checkpoint recovery log scan byte limit exceeded",
            ));
        }
        self.admit_total(checkpoint, log)
    }
}

pub(crate) fn check_witnessed_length(length: u64, boundary: u64) -> io::Result<()> {
    if length != boundary {
        return Err(record::invalid_data(
            "log has an unacknowledged tail; open a writable store to recover it first",
        ));
    }
    Ok(())
}

pub(crate) struct CheckpointReadBudget(AtomicU64);

impl CheckpointReadBudget {
    pub(crate) fn new(bytes: u64) -> Self {
        Self(AtomicU64::new(bytes))
    }

    pub(crate) fn charge(&self, bytes: u64) -> io::Result<()> {
        let mut remaining = self.0.load(Ordering::Relaxed);
        loop {
            let next = remaining.checked_sub(bytes).ok_or_else(|| {
                io::Error::new(
                    io::ErrorKind::InvalidInput,
                    "rebuild base checkpoint read byte limit exceeded",
                )
            })?;
            match self.0.compare_exchange_weak(
                remaining,
                next,
                Ordering::Relaxed,
                Ordering::Relaxed,
            ) {
                Ok(_) => return Ok(()),
                Err(current) => remaining = current,
            }
        }
    }
}

#[derive(Default)]
pub(crate) struct IndexAdmission<'a> {
    pub(crate) max_live_keys: Option<usize>,
    pub(crate) max_file_bytes: Option<u64>,
    pub(crate) max_tail_bytes: Option<u64>,
    pub(crate) recovery_scan: RecoveryScanLimits,
    pub(crate) max_view_blocks: Option<usize>,
    pub(crate) read_budget: Option<&'a CheckpointReadBudget>,
}

fn view_block_capacity(max_blocks: usize) -> u64 {
    // View limits have already been validated against the supported maximum.
    max_blocks as u64 * MAX_CHECKPOINT_VIEW_BLOCK_BYTES as u64
}

// The fixed fields and the key bytes determine the encoded size. Packing
// can still require extra blocks, so the writer checks each entry as it goes.
pub(crate) fn admit_streaming_size(
    count: u64,
    key_bytes: u64,
    limits: CheckpointViewLimits,
) -> io::Result<u64> {
    let file_limit = || {
        io::Error::new(
            io::ErrorKind::InvalidInput,
            "checkpoint exceeds configured file size limit",
        )
    };
    let payload = count
        .checked_mul(ENTRY_FIXED_BYTES)
        .and_then(|bytes| bytes.checked_add(key_bytes))
        .ok_or_else(file_limit)?;
    let size = payload
        .checked_add(HEADER_BYTES + DIGEST_BYTES)
        .filter(|&size| size <= limits.max_file_bytes)
        .ok_or_else(file_limit)?;
    if payload > view_block_capacity(limits.max_blocks) {
        return Err(block_limit_error());
    }
    Ok(size)
}

pub(crate) fn block_limit_error() -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidInput,
        "checkpoint has too many view blocks",
    )
}

// Verify the independently trusted index file and its declared log binding.
// Use this only when the caller verifies the actual log range separately.
// The last visitor argument borrows the preceding key (empty for entry zero).
pub(crate) fn visit_index_file(
    file: &File,
    log_length: u64,
    witness_boundary: u64,
    trusted_digest: &[u8; 32],
    admission: IndexAdmission<'_>,
    visit: impl FnMut(
        u64,
        &[u8; 2],
        &[u8],
        &[u8; 16],
        ValueLocation,
        Option<&[u8]>,
        &[u8],
    ) -> io::Result<()>,
) -> io::Result<VerifiedCheckpoint> {
    let length = file.metadata()?.len();
    visit_index_reader(
        PositionalReader::new(file, 0),
        length,
        log_length,
        witness_boundary,
        trusted_digest,
        admission,
        visit,
    )
}

fn visit_index_reader(
    source: impl Read,
    length: u64,
    log_length: u64,
    witness_boundary: u64,
    trusted_digest: &[u8; 32],
    admission: IndexAdmission<'_>,
    mut visit: impl FnMut(
        u64,
        &[u8; 2],
        &[u8],
        &[u8; 16],
        ValueLocation,
        Option<&[u8]>,
        &[u8],
    ) -> io::Result<()>,
) -> io::Result<VerifiedCheckpoint> {
    if admission.max_file_bytes.is_some_and(|max| length > max) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "checkpoint exceeds configured file size limit",
        ));
    }
    if length < HEADER_BYTES + DIGEST_BYTES {
        return Err(record::invalid_data("incomplete index checkpoint"));
    }
    let payload_len = length - DIGEST_BYTES;
    // A block can hold at most this many bytes. Packed entries can still
    // require extra blocks, so the visitor checks the actual layout.
    if admission
        .max_view_blocks
        .is_some_and(|max| payload_len - HEADER_BYTES > view_block_capacity(max))
    {
        return Err(block_limit_error());
    }
    if let Some(budget) = admission.read_budget {
        budget.charge(length)?;
    }
    // A historical view hashes only its declared prefix. Its size is
    // checked after reading the header, before visiting any entries.
    admission.recovery_scan.admit_total(
        length,
        Some(
            if admission.recovery_scan.prefix_only || admission.recovery_scan.defer_prefix {
                0
            } else {
                log_length
            },
        ),
    )?;
    let mut reader = BufReader::new(source.take(length));
    let mut digest = Sha256::new();
    let mut header = [0_u8; HEADER_BYTES as usize];
    read_checked(&mut reader, &mut digest, &mut header)?;
    let inline_allowed = match &header[..8] {
        magic if magic == MAGIC => false,
        magic if magic == MAGIC_INLINE => true,
        _ => return Err(record::invalid_data("unknown index checkpoint version")),
    };
    let prefix = u64::from_le_bytes(header[8..16].try_into().expect("eight bytes"));
    let count = u64::from_le_bytes(header[16..24].try_into().expect("eight bytes"));
    let peak = u64::from_le_bytes(header[24..32].try_into().expect("eight bytes"));
    let codec = u32::from_le_bytes(header[32..36].try_into().expect("four bytes"));
    if codec != RECORD_CODEC_VERSION {
        return Err(record::invalid_data(
            "unsupported checkpoint record codec version",
        ));
    }
    let expected_log_digest: [u8; 32] = header[36..68].try_into().expect("32 bytes");
    if peak < count {
        return Err(record::invalid_data(
            "checkpoint peak is below its key count",
        ));
    }
    let peak = usize::try_from(peak)
        .map_err(|_| record::invalid_data("checkpoint peak does not fit this platform"))?;
    if admission.max_live_keys.is_some_and(|max| peak > max) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "recovery live key limit would be exceeded by checkpoint history",
        ));
    }
    if prefix < crate::witness::LOG_HEADER_SIZE as u64
        || prefix > witness_boundary
        || prefix > log_length
    {
        return Err(record::invalid_data(
            "checkpoint boundary is outside the witnessed log",
        ));
    }
    // Even an empty value needs a fixed entry plus at least one key byte.
    if count > (payload_len - HEADER_BYTES) / MIN_ENTRY_BYTES {
        return Err(record::invalid_data("impossible checkpoint entry count"));
    }
    // Use the unverified prefix only for early rejection. Every admitted
    // checkpoint still goes through entry, digest and log-prefix verification.
    if let Some(limit) = admission.max_tail_bytes {
        checked_tail_bytes(log_length, prefix, limit)?;
    }
    admission
        .recovery_scan
        .admit(log_length, prefix, witness_boundary, length)?;
    let mut consumed = HEADER_BYTES;
    let mut keys = [[0_u8; record::MAX_KEY]; 2];
    let [mut previous, mut current] = keys.each_mut();
    let mut previous_len = 0;
    let mut key_bytes = 0_u64;
    let mut inline = Vec::new();
    for _ in 0..count {
        let entry_start = consumed;
        let mut key_len = [0_u8; 2];
        read_checked(&mut reader, &mut digest, &mut key_len)?;
        let key_len_bytes = key_len;
        let key_len = u16::from_le_bytes(key_len_bytes) as usize;
        if key_len == 0 || key_len > record::MAX_KEY {
            return Err(record::invalid_data("invalid checkpoint key length"));
        }
        let entry_len = ENTRY_FIXED_BYTES + key_len as u64;
        consumed = consumed
            .checked_add(entry_len)
            .ok_or_else(|| record::invalid_data("checkpoint length overflow"))?;
        if consumed > payload_len {
            return Err(record::invalid_data("checkpoint entry exceeds file"));
        }
        let key = &mut current[..key_len];
        read_checked(&mut reader, &mut digest, key)?;
        let mut tail = [0_u8; 16];
        read_checked(&mut reader, &mut digest, &mut tail)?;
        let offset = u64::from_le_bytes(tail[..8].try_into().expect("eight bytes"));
        let raw_len = u32::from_le_bytes(tail[8..12].try_into().expect("four bytes"));
        let (value_len, is_inline) = decode_value_length(raw_len)?;
        if is_inline && !inline_allowed {
            return Err(record::invalid_data(
                "inline value in an EMDAIDX1 checkpoint",
            ));
        }
        let checksum = u32::from_le_bytes(tail[12..].try_into().expect("four bytes"));
        if value_len > record::MAX_VALUE
            || offset < crate::witness::LOG_HEADER_SIZE as u64
            || offset
                .checked_add(value_len as u64)
                .is_none_or(|end| end > prefix)
        {
            return Err(record::invalid_data(
                "checkpoint value location outside log prefix",
            ));
        }
        if previous[..previous_len].cmp(key).is_ge() {
            return Err(record::invalid_data(
                "checkpoint keys are not strictly ordered",
            ));
        }
        if is_inline {
            consumed = consumed
                .checked_add(value_len as u64)
                .filter(|consumed| *consumed <= payload_len)
                .ok_or_else(|| record::invalid_data("checkpoint entry exceeds file"))?;
            inline.resize(value_len, 0);
            read_checked(&mut reader, &mut digest, &mut inline)?;
            // A damaged inline value is an error, never a fallback to the log.
            if crate::record::crc32_ieee(&inline) != checksum {
                return Err(record::invalid_data(
                    "checkpoint inline value checksum mismatch",
                ));
            }
        }
        key_bytes += key_len as u64;
        visit(
            entry_start,
            &key_len_bytes,
            key,
            &tail,
            ValueLocation::new(offset, value_len, checksum),
            is_inline.then_some(&inline[..]),
            &previous[..previous_len],
        )?;
        previous_len = key_len;
        std::mem::swap(&mut previous, &mut current);
    }
    if consumed != payload_len {
        return Err(record::invalid_data("trailing data in index checkpoint"));
    }
    let mut expected = [0_u8; 32];
    reader.read_exact(&mut expected)?;
    if digest.finalize().as_slice() != expected || &expected != trusted_digest {
        return Err(record::invalid_data("index checkpoint checksum mismatch"));
    }
    Ok(VerifiedCheckpoint {
        prefix,
        peak,
        log_digest: expected_log_digest,
        key_bytes,
        file_bytes: length,
        count,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Store, cleanup_abandoned_staging};
    use std::io::BufRead;
    use std::process::{Command, Stdio};
    use std::sync::mpsc;
    use std::time::Duration;

    fn pause() -> io::Result<()> {
        println!("CHECKPOINT_CRASH_BOUNDARY_REACHED");
        std::io::stdout().flush()?;
        loop {
            std::thread::park();
        }
    }

    #[test]
    fn streaming_checkpoint_rejects_impossible_count_before_visiting_entries() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join("store");
        let destination = root.path().join("checkpoint");
        let store = Store::open(&path).unwrap();
        store.put(b"a", b"value").unwrap();
        drop(store);
        let (log, index) = Log::open(&path, false).unwrap();
        let length = log.len().unwrap();
        for (limits, reason) in [
            (
                CheckpointViewLimits {
                    max_file_bytes: HEADER_BYTES + DIGEST_BYTES + MIN_ENTRY_BYTES - 1,
                    ..Default::default()
                },
                "checkpoint exceeds configured file size limit",
            ),
            (
                CheckpointViewLimits {
                    max_blocks: 0,
                    ..Default::default()
                },
                "checkpoint has too many view blocks",
            ),
        ] {
            let error = create_streaming_tracked(
                &log,
                1,
                1,
                &destination,
                |_| panic!("rejected writer visited entries"),
                |_| panic!("rejected writer attempted publication"),
                StreamingOptions {
                    limits: Some(limits),
                    tracker: None,
                    verified_log: VerifiedLog::from_replay(
                        length,
                        hash_log_prefix(&log, length).unwrap(),
                    ),
                    pending_tail: None,
                    inline_values: false,
                },
            )
            .unwrap_err();
            assert_eq!(error.kind(), io::ErrorKind::InvalidInput);
            assert_eq!(error.to_string(), reason);
            assert!(!destination.exists());
        }
        let digest = create_streaming_tracked(
            &log,
            1,
            1,
            &destination,
            |emit| emit(b"a", index[b"a".as_slice()]),
            crate::directory::sync_existing,
            StreamingOptions {
                limits: Some(CheckpointViewLimits {
                    max_file_bytes: HEADER_BYTES + DIGEST_BYTES + MIN_ENTRY_BYTES,
                    max_blocks: 1,
                }),
                tracker: None,
                verified_log: VerifiedLog::from_replay(
                    length,
                    hash_log_prefix(&log, length).unwrap(),
                ),
                pending_tail: None,
                inline_values: false,
            },
        )
        .unwrap();
        let view = crate::CheckpointView::open(&path, &destination, &digest).unwrap();
        assert_eq!(
            view.get(b"a").unwrap().as_deref(),
            Some(b"value".as_slice())
        );
    }

    #[test]
    fn checkpoint_crash_child() {
        let Ok(parent) = std::env::var("EMDA_CHECKPOINT_CRASH_PATH") else {
            return;
        };
        let parent = Path::new(&parent);
        let stage = std::env::var("EMDA_CHECKPOINT_CRASH_STAGE").unwrap();
        let (log, index) = Log::open(&parent.join("source"), false).unwrap();
        create_with_hooks(
            &log,
            &index,
            &parent.join("checkpoint"),
            |_| {
                if stage == "published" {
                    pause()
                } else {
                    Ok(())
                }
            },
            || if stage == "staged" { pause() } else { Ok(()) },
        )
        .unwrap();
    }

    #[test]
    fn nested_checkpoint_verification_keeps_separate_read_positions() {
        use std::io::{Seek, SeekFrom};

        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("source");
        let checkpoint = directory.path().join("checkpoint");
        let store = Store::open(&path).unwrap();
        let keys: Vec<_> = (0..48_u8)
            .map(|id| vec![id; if id % 2 == 0 { record::MAX_KEY } else { 1 }])
            .collect();
        let batch: Vec<_> = keys
            .iter()
            .map(|key| crate::BatchOperation::Put {
                key,
                value: b"value",
            })
            .collect();
        store.write_batch(&batch).unwrap();
        let digest = store.checkpoint_to(&checkpoint).unwrap();
        let boundary = std::fs::metadata(path.join("records.log")).unwrap().len();
        let mut file = File::open(&checkpoint).unwrap();
        file.seek(SeekFrom::Start(9)).unwrap();

        let mut seen = 0;
        visit_index_file(
            &file,
            boundary,
            boundary,
            &digest,
            IndexAdmission::default(),
            |_, _, key, _, _, _, _| {
                if seen == 0 {
                    let mut nested = 0;
                    visit_index_file(
                        &file,
                        boundary,
                        boundary,
                        &digest,
                        IndexAdmission::default(),
                        |_, _, key, _, _, _, _| {
                            assert_eq!(key, keys[nested]);
                            nested += 1;
                            Ok(())
                        },
                    )?;
                    assert_eq!(nested, keys.len());
                }
                assert_eq!(key, keys[seen]);
                seen += 1;
                Ok(())
            },
        )
        .unwrap();
        assert_eq!(seen, keys.len());
        assert_eq!(file.stream_position().unwrap(), 9);
    }

    #[test]
    fn streamed_writer_rejects_bad_counts_order_and_locations_before_publication() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("source");
        let store = Store::open(&path).unwrap();
        store.put(b"a", b"one").unwrap();
        store.put(b"b", b"two").unwrap();
        drop(store);
        let (log, index) = Log::open(&path, false).unwrap();
        for mode in ["count", "order", "location"] {
            let destination = directory.path().join(mode);
            let result = create_streaming_with_sync(
                &log,
                2,
                2,
                &destination,
                |emit| {
                    match mode {
                        "count" => emit(b"a", index[b"a".as_slice()])?,
                        "order" => {
                            emit(b"b", index[b"b".as_slice()])?;
                            emit(b"a", index[b"a".as_slice()])?;
                        }
                        _ => {
                            let mut invalid = index[b"a".as_slice()];
                            invalid.offset = log.len()? + 1;
                            emit(b"a", invalid)?;
                            emit(b"b", index[b"b".as_slice()])?;
                        }
                    }
                    Ok(())
                },
                |parent| File::open(parent)?.sync_all(),
                None,
            );
            assert!(result.is_err(), "{mode} stream was accepted");
            assert!(!destination.exists());
        }
    }

    #[test]
    fn streamed_writer_rechecks_replayed_log_before_publication() {
        use std::os::unix::fs::FileExt;

        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("source");
        let base = directory.path().join("base");
        let destination = directory.path().join("checkpoint");
        let store = Store::open(&path).unwrap();
        let prefix = std::fs::metadata(path.join("records.log")).unwrap().len();
        let base_digest = store.checkpoint_to(&base).unwrap();
        store.put(b"a", b"one").unwrap();
        drop(store);
        let (log, index) = Log::open(&path, false).unwrap();
        let end = log.len().unwrap();
        let (verified, _) = visit_file(
            &File::open(base).unwrap(),
            &log,
            end,
            None,
            &base_digest,
            None,
            |_, _, _, _, _, _| Ok(()),
        )
        .unwrap();
        let suffix_digest = log
            .visit_checkpoint_suffix(prefix, end, prefix, None, |_, _| Ok(()))
            .unwrap()
            .unwrap();
        let verified_log =
            bind_replayed_log(&log, prefix, end, &verified.log_digest, &suffix_digest).unwrap();
        let replacement = record::encode(record::Operation::Put, b"b", b"one").unwrap();
        assert_eq!(end - prefix, replacement.len() as u64);
        let error = create_streaming_tracked(
            &log,
            1,
            1,
            &destination,
            |emit| {
                emit(b"a", index[b"a".as_slice()])?;
                std::fs::OpenOptions::new()
                    .write(true)
                    .open(path.join("records.log"))?
                    .write_all_at(&replacement, prefix)
            },
            |_| panic!("checkpoint publication was reached"),
            StreamingOptions {
                verified_log,
                limits: None,
                tracker: None,
                pending_tail: None,
                inline_values: false,
            },
        )
        .unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::InvalidData);
        assert_eq!(error.to_string(), "checkpoint does not match log prefix");
        assert!(!destination.exists());
    }

    #[test]
    fn ordinary_checkpoint_rejects_a_same_length_log_change_after_replay_reads_it() {
        use crate::log_io::replay_fault::ReplaceAfterRead;
        use std::sync::Arc;
        use std::sync::atomic::{AtomicBool, Ordering};

        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("source");
        let destination = directory.path().join("checkpoint");
        let store = Store::open(&path).unwrap();
        store.put(b"a", b"one").unwrap();
        drop(store);
        let (mut log, index) = Log::open(&path, false).unwrap();
        let end = log.len().unwrap();
        let replacement = record::encode(record::Operation::Put, b"b", b"one").unwrap();
        let fired = Arc::new(AtomicBool::new(false));
        log.replace_io_for_test(Box::new(ReplaceAfterRead {
            file: std::fs::OpenOptions::new()
                .read(true)
                .write(true)
                .open(path.join("records.log"))
                .unwrap(),
            observed: 0..end,
            replace_at: end - replacement.len() as u64,
            replacement,
            fired: Arc::clone(&fired),
        }));
        let error = create_with_sync(&log, &index, &destination, |parent| {
            File::open(parent)?.sync_all()
        })
        .unwrap_err();
        assert!(fired.load(Ordering::Relaxed));
        assert_eq!(error.kind(), io::ErrorKind::InvalidData);
        assert_eq!(error.to_string(), "checkpoint does not match log prefix");
        assert!(!destination.exists());
    }

    #[test]
    fn interrupted_checkpoint_staging_and_publication_are_reclaimable() {
        for mode in ["staged", "published"] {
            let directory = tempfile::tempdir().unwrap();
            let source_path = directory.path().join("source");
            let checkpoint = directory.path().join("checkpoint");
            let store = Store::open(&source_path).unwrap();
            store.put(b"key", b"value").unwrap();
            let original_log = std::fs::read(source_path.join("records.log")).unwrap();
            drop(store);
            let mut child = Command::new(std::env::current_exe().unwrap())
                .args([
                    "--exact",
                    "checkpoint::tests::checkpoint_crash_child",
                    "--nocapture",
                ])
                .env("EMDA_CHECKPOINT_CRASH_PATH", directory.path())
                .env("EMDA_CHECKPOINT_CRASH_STAGE", mode)
                .stdout(Stdio::piped())
                .spawn()
                .unwrap();
            let output = child.stdout.take().unwrap();
            let (sender, receiver) = mpsc::channel();
            std::thread::spawn(move || {
                for line in std::io::BufReader::new(output)
                    .lines()
                    .map_while(Result::ok)
                {
                    if line.contains("CHECKPOINT_CRASH_BOUNDARY_REACHED") {
                        let _ = sender.send(());
                        break;
                    }
                }
            });
            let reached = receiver.recv_timeout(Duration::from_secs(20));
            let busy = cleanup_abandoned_staging(directory.path());
            child.kill().unwrap();
            child.wait().unwrap();
            reached.expect("checkpoint child did not reach boundary");
            assert_eq!(busy.unwrap_err().kind(), io::ErrorKind::WouldBlock);
            let cleaned =
                crate::test_support::retry_lock(|| cleanup_abandoned_staging(directory.path()))
                    .unwrap();
            assert_eq!(cleaned.removed_markers, 1);
            assert_eq!(cleaned.removed_payloads, usize::from(mode == "staged"));
            assert_eq!(
                std::fs::read(source_path.join("records.log")).unwrap(),
                original_log
            );
            let digest = if mode == "staged" {
                assert!(!checkpoint.exists());
                let store = crate::test_support::retry_lock(|| Store::open(&source_path)).unwrap();
                store.checkpoint_to(&checkpoint).unwrap()
            } else {
                // The digest is read from this fixture only to validate the
                // published bytes; real callers must protect it separately.
                let bytes = std::fs::read(&checkpoint).unwrap();
                bytes[bytes.len() - 32..].try_into().unwrap()
            };
            let recovered = crate::test_support::retry_lock(|| {
                Store::open_with_checkpoint(&source_path, &checkpoint, &digest)
            })
            .unwrap();
            assert_eq!(
                recovered.get(b"key").unwrap().as_deref(),
                Some(&b"value"[..])
            );
        }
    }
}
