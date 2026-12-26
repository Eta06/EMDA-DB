//! Bounded-memory, read-only access to a trusted historical checkpoint index.
use crate::checkpoint;
use crate::checkpoint_store::LiveSize;
use crate::log::{Log, ValueLocation};
use crate::record;
use crate::{Entry, MAX_SCAN_BYTES, MAX_SCAN_ENTRIES};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs::File;
use std::io;
use std::num::NonZeroU32;
use std::ops::ControlFlow;
use std::os::unix::fs::FileExt;
use std::path::Path;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, Weak};

/// Maximum number of index blocks retained in one checkpoint view.
pub const MAX_CHECKPOINT_VIEW_BLOCKS: usize = 131_072;
/// Maximum checkpoint index bytes read into memory for one block.
pub const MAX_CHECKPOINT_VIEW_BLOCK_BYTES: usize = 32 * 1024;
// Store up to 256 bytes of each block's first key in a packed directory array
// so binary search resolves long shared prefixes (such as document and index
// key namespaces) without reading intermediate checkpoint blocks. Keys sharing
// a longer prefix still fall back to verifying the complete block.
const MAX_FIRST_KEY_PREFIX_BYTES: usize = 256;
// A sparse directory of entry offsets reduces per-lookup decoding work while
// retaining the full block read and SHA-256 verification on every access.
const LANDMARK_INTERVAL: usize = 16;
// Offsets point strictly inside a verified block, leaving the high bit
// available for a single fixed-width stride. Never persisted.
const STRIDE_TAG: u16 = 1 << 15;
const _: () = assert!(MAX_CHECKPOINT_VIEW_BLOCK_BYTES <= STRIDE_TAG as usize);
const MIN_ENTRY_BYTES: usize = checkpoint::ENTRY_FIXED_BYTES as usize + 1;
const MAX_ENTRY_BYTES: usize =
    checkpoint::ENTRY_FIXED_BYTES as usize + record::MAX_KEY + checkpoint::MAX_INLINE_VALUE_BYTES;
const MAX_BLOCK_LANDMARKS: usize =
    (MAX_CHECKPOINT_VIEW_BLOCK_BYTES / MIN_ENTRY_BYTES - 1) / LANDMARK_INTERVAL;
// Experimental reader-side block target, selected only through
// `EMDA_PROBE_CHECKPOINT_BLOCK_BYTES` (4096, 8192 or 16384). Blocks are a
// directory over the unchanged checkpoint file, so this never changes the
// on-disk format. Without the probe the 32 KiB behavior is unchanged.
pub(crate) fn requested_block_bytes() -> usize {
    static REQUESTED: std::sync::OnceLock<usize> = std::sync::OnceLock::new();
    *REQUESTED.get_or_init(|| {
        match std::env::var("EMDA_PROBE_CHECKPOINT_BLOCK_BYTES")
            .ok()
            .and_then(|value| value.parse().ok())
        {
            Some(bytes @ (4096 | 8192 | 16384)) => bytes,
            _ => MAX_CHECKPOINT_VIEW_BLOCK_BYTES,
        }
    })
}

pub(crate) const POINT_PAGE: usize = 4096;
// One contained group and at most one crossing singleton start per page.
// Limit directory expansion even when the caller admits much larger bases.
const MAX_POINT_BLOCKS: usize = 65_536;
const _: () = assert!(MAX_ENTRY_BYTES < POINT_PAGE);

pub(crate) struct ViewOptions {
    pub(crate) limits: CheckpointViewLimits,
    pub(crate) max_checkpoint_read_bytes: Option<u64>,
    pub(crate) point_reads: bool,
}

impl From<CheckpointViewLimits> for ViewOptions {
    fn from(limits: CheckpointViewLimits) -> Self {
        Self {
            limits,
            max_checkpoint_read_bytes: None,
            point_reads: false,
        }
    }
}

fn point_group_limit(file_bytes: u64, max_blocks: usize) -> Option<usize> {
    let pages = file_bytes.div_ceil(POINT_PAGE as u64);
    if pages > (max_blocks.min(MAX_POINT_BLOCKS) / 2) as u64 {
        return None;
    }
    Some(2 * pages as usize)
}

// The verified ordering guarantees previous < first. Any separator in
// (previous, first] routes all existing keys correctly. A missing key in
// the gap can land on either side and is checked against real entries.
// Keep the actual key length for the full-block fallback when a 256-byte
// prefix cannot separate these neighbors.
fn point_separator_len(previous: &[u8], first: &[u8]) -> usize {
    let common = previous
        .iter()
        .zip(first)
        .take(MAX_FIRST_KEY_PREFIX_BYTES)
        .take_while(|(a, b)| a == b)
        .count();
    if common == MAX_FIRST_KEY_PREFIX_BYTES {
        first.len()
    } else {
        common + 1
    }
}

// A cloned fd shares read-ahead state with scans. Reopen the pinned inode
// instead. Advice is optional. Never retry an actual read or verification
// failure on the other handle.
#[cfg(target_os = "linux")]
fn random_reader(checkpoint: &File) -> Option<File> {
    use std::os::fd::AsRawFd;
    use std::os::unix::fs::MetadataExt;
    let file = File::open(format!("/proc/self/fd/{}", checkpoint.as_raw_fd())).ok()?;
    let a = checkpoint.metadata().ok()?;
    let b = file.metadata().ok()?;
    if (a.dev(), a.ino()) != (b.dev(), b.ino()) {
        return None;
    }
    rustix::fs::fadvise(&file, 0, None, rustix::fs::Advice::Random).ok()?;
    Some(file)
}

#[cfg(not(target_os = "linux"))]
fn random_reader(_: &File) -> Option<File> {
    None
}

// A smaller target is used only when even the worst packing fits the
// configured directory: a block closes with less than one maximum entry
// unused, so it holds more than `target - max_entry` bytes.
fn block_target(requested: usize, limits: CheckpointViewLimits, file_bytes: u64) -> usize {
    if requested >= MAX_CHECKPOINT_VIEW_BLOCK_BYTES {
        return MAX_CHECKPOINT_VIEW_BLOCK_BYTES;
    }
    // The target is chosen before reading the header. Allow for the largest
    // entry any supported writer could have produced, even with inline off now.
    let min_fill = (requested - MAX_ENTRY_BYTES) as u64;
    if file_bytes.div_ceil(min_fill) <= limits.max_blocks as u64 {
        requested
    } else {
        MAX_CHECKPOINT_VIEW_BLOCK_BYTES
    }
}

/// Largest checkpoint file accepted by the bounded view.
pub const MAX_CHECKPOINT_VIEW_FILE_BYTES: u64 =
    MAX_CHECKPOINT_VIEW_BLOCKS as u64 * MAX_CHECKPOINT_VIEW_BLOCK_BYTES as u64 + 100;

/// Per-view admission limits for checkpoint verification and its block directory.
/// The block and file limits bound the capacities requested for the sparse
/// directory and its packed landmark offsets. Allocator overhead, temporary
/// buffers and other views have separate memory costs.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct CheckpointViewLimits {
    /// Maximum verified checkpoint file length in bytes.
    pub max_file_bytes: u64,
    /// Maximum number of retained block-directory entries.
    pub max_blocks: usize,
}

impl Default for CheckpointViewLimits {
    fn default() -> Self {
        Self {
            max_file_bytes: MAX_CHECKPOINT_VIEW_FILE_BYTES,
            max_blocks: MAX_CHECKPOINT_VIEW_BLOCKS,
        }
    }
}

impl CheckpointViewLimits {
    pub(crate) fn validate(self) -> io::Result<()> {
        if self.max_file_bytes > MAX_CHECKPOINT_VIEW_FILE_BYTES
            || self.max_blocks > MAX_CHECKPOINT_VIEW_BLOCKS
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "checkpoint view limits exceed the supported maximum",
            ));
        }
        Ok(())
    }

    fn max_landmarks(self) -> usize {
        // Each recorded offset follows at least LANDMARK_INTERVAL distinct
        // entries. A block's first entry needs no offset.
        let from_bytes = self.max_file_bytes / (MIN_ENTRY_BYTES * LANDMARK_INTERVAL) as u64;
        let from_blocks = self.max_blocks * MAX_BLOCK_LANDMARKS;
        from_bytes.min(from_blocks as u64) as usize
    }

    fn max_first_key_bytes(self) -> usize {
        let from_blocks = self.max_blocks.saturating_mul(MAX_FIRST_KEY_PREFIX_BYTES);
        let from_file = usize::try_from(self.max_file_bytes).unwrap_or(usize::MAX);
        from_blocks.min(from_file)
    }
}

fn reserve_directory_slot<T>(
    directory: &mut Vec<T>,
    limit: usize,
    remaining_bytes: u64,
    min_stride: usize,
    limit_error: impl FnOnce() -> io::Error,
) -> io::Result<()> {
    if directory.len() >= limit {
        return Err(limit_error());
    }
    if directory.len() == directory.capacity() {
        // The current slot is needed now. Each subsequent slot requires
        // at least min_stride more input bytes. Cap geometric growth near
        // EOF without using the file size as an admission decision.
        let extra = usize::try_from(remaining_bytes / min_stride as u64).unwrap_or(usize::MAX);
        let capacity = directory
            .capacity()
            .saturating_mul(2)
            .max(4)
            .min(limit)
            .min((directory.len() + 1).saturating_add(extra));
        directory
            .try_reserve_exact(capacity - directory.len())
            .map_err(|_| io::Error::other("checkpoint block directory allocation failed"))?;
    }
    Ok(())
}

fn reserve_directory_bytes(
    buffer: &mut Vec<u8>,
    added: usize,
    limit: usize,
    limit_error: impl FnOnce() -> io::Error,
) -> io::Result<()> {
    let needed = buffer
        .len()
        .checked_add(added)
        .filter(|&total| total <= limit)
        .ok_or_else(limit_error)?;
    if needed > buffer.capacity() {
        let capacity = buffer
            .capacity()
            .saturating_mul(2)
            .max(needed)
            .max(64)
            .min(limit);
        buffer
            .try_reserve_exact(capacity - buffer.len())
            .map_err(|_| io::Error::other("checkpoint block directory allocation failed"))?;
    }
    Ok(())
}

// A block starts after the header and at most 131,071 earlier blocks.
// Its end and the checkpoint length may exceed u32::MAX. Only the start
// is narrowed, after the directory slot limit has been enforced.
const _: () = {
    let last_start = checkpoint::HEADER_BYTES
        + (MAX_CHECKPOINT_VIEW_BLOCKS as u64 - 1) * MAX_CHECKPOINT_VIEW_BLOCK_BYTES as u64;
    assert!(last_start <= u32::MAX as u64);
};

struct Block {
    // The routing separator can be a proper prefix of the first key.
    first_key_start: u32,
    first_key_len: u16,
    offset: u32,
    // Stored only in memory. A view block is at most 32 KiB.
    length: u16,
    digest: [u8; 32],
    landmark_end: u32,
}

// Narrow large directories by the first byte that varies across the
// verified routing separators. Equal prefixes longer than the retained
// bytes still need the ordinary checked block comparison.
struct BlockRadix {
    shared: usize,
    starts: [u32; 257],
}

impl BlockRadix {
    fn build(blocks: &[Block], keys: &[u8]) -> Option<Box<Self>> {
        if blocks.len() < 512 {
            return None;
        }
        let prefix = |block: &Block| {
            let start = block.first_key_start as usize;
            &keys[start..start + usize::from(block.first_key_len).min(MAX_FIRST_KEY_PREFIX_BYTES)]
        };
        let first = prefix(&blocks[0]);
        let last = prefix(blocks.last()?);
        let shared = first.iter().zip(last).position(|(a, b)| a != b)?;
        let mut radix = Box::new(Self {
            shared,
            starts: [0; 257],
        });
        // Strict separator order guarantees every intermediate prefix
        // contains the differing byte. Count by byte, then prefix-sum.
        for block in blocks {
            radix.starts[usize::from(prefix(block)[shared]) + 1] += 1;
        }
        for i in 1..=256 {
            radix.starts[i] += radix.starts[i - 1];
        }
        Some(radix)
    }

    fn bounds(&self, keys: &[u8], key: &[u8]) -> (usize, usize) {
        if key.len() <= self.shared || !key.starts_with(&keys[..self.shared]) {
            return (0, self.starts[256] as usize);
        }
        let byte = usize::from(key[self.shared]);
        // An empty bucket still selects its predecessor via low - 1.
        (self.starts[byte] as usize, self.starts[byte + 1] as usize)
    }
}

fn compare_key_prefix(
    prefix: &[u8],
    first_key_len: usize,
    key: &[u8],
) -> Option<std::cmp::Ordering> {
    let shared = prefix.len().min(key.len());
    let comparison = prefix[..shared].cmp(&key[..shared]);
    if comparison != std::cmp::Ordering::Equal {
        return Some(comparison);
    }
    if first_key_len <= prefix.len() || key.len() <= prefix.len() {
        return Some(first_key_len.cmp(&key.len()));
    }
    None
}

struct BlockBuilder {
    first_key_start: u32,
    first_key_len: u16,
    offset: u64,
    length: usize,
    digest: Sha256,
    entries: usize,
    stride: usize,
}

impl BlockBuilder {
    fn finish(self, landmarks: &mut Vec<u16>) -> io::Result<Block> {
        // Keep ordinary offsets until the last entry proves the entire
        // block has equal encoded widths. A short block saves no space.
        let count = (self.entries - 1) / LANDMARK_INTERVAL;
        if count >= 2 && self.stride != 0 {
            landmarks.truncate(landmarks.len() - count);
            landmarks.push(STRIDE_TAG | self.stride as u16);
        }
        Ok(Block {
            first_key_start: self.first_key_start,
            first_key_len: self.first_key_len,
            offset: u32::try_from(self.offset)
                .map_err(|_| record::invalid_data("checkpoint block offset overflow"))?,
            length: u16::try_from(self.length)
                .map_err(|_| record::invalid_data("checkpoint block length overflow"))?,
            digest: self.digest.finalize().into(),
            landmark_end: u32::try_from(landmarks.len())
                .map_err(|_| record::invalid_data("checkpoint landmark directory overflow"))?,
        })
    }
}

/// A read-only historical view of a verified checkpoint, with a bounded
/// in-memory block directory. It holds a shared advisory store lock and cannot
/// coexist with a cooperating writer. It does not validate or apply log records
/// after the checkpoint boundary, and therefore is not necessarily current.
/// The trusted digest must be stored independently from the checkpoint file.
pub struct CheckpointView {
    pub(crate) log: Arc<Log>,
    index: Arc<CheckpointIndex>,
    prefix: u64,
    log_digest: [u8; 32],
    keys: u64,
    peak: usize,
    trusted_digest: [u8; 32],
    limits: CheckpointViewLimits,
    has_tail: bool,
    pub(crate) verified_prefix_directly: bool,
    pub(crate) witnessed_boundary: u64,
    // Borrowed snapshots rely on their still-live store's lock instead.
    _lock_file: Option<crate::store_lock::StoreLock>,
}

// A snapshot pins the exact file and directory verified together at open.
struct CheckpointIndex {
    // Derived from the same entry stream as the trusted directory. Never
    // reused for another base or as a substitute for block verification.
    live_size: LiveSize,
    file: File,
    point_file: Option<File>,
    radix: Option<Box<BlockRadix>>,
    blocks: Vec<Block>,
    first_keys: Vec<u8>,
    landmarks: Vec<u16>,
    read_budget: Option<checkpoint::CheckpointReadBudget>,
    cache: BlockCache,
    block_target: usize,
}

/// Usage of a checkpoint's verified-block cache.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
#[non_exhaustive]
pub struct CheckpointBlockCacheStatus {
    /// Inclusive limit on cached block bytes; zero disables the cache.
    pub limit_bytes: usize,
    /// Bytes of verified blocks currently cached.
    pub cached_bytes: usize,
    /// Blocks currently cached.
    pub cached_blocks: usize,
    /// Lookups served from the cache.
    pub hits: u64,
    /// Lookups that read and verified a block from the file.
    pub misses: u64,
}

// A one-based ID keeps each optional link at four bytes. Positions are
// already checked against the verified block directory before cache access.
const _: () = assert!(MAX_CHECKPOINT_VIEW_BLOCKS <= u32::MAX as usize);

fn cache_id(position: usize) -> NonZeroU32 {
    debug_assert!(position < MAX_CHECKPOINT_VIEW_BLOCKS);
    NonZeroU32::new(position as u32 + 1).expect("one-based block ID")
}

// Links are immutable directory positions, so rehashing cannot invalidate
// them. A hit only relinks its neighbours and the previous newest block.
struct CachedBlock {
    bytes: Arc<[u8]>,
    older: Option<NonZeroU32>,
    newer: Option<NonZeroU32>,
}

#[derive(Default)]
struct CacheState {
    limit: usize,
    used: usize,
    blocks: HashMap<NonZeroU32, CachedBlock>,
    oldest: Option<NonZeroU32>,
    newest: Option<NonZeroU32>,
    hits: u64,
    misses: u64,
}

impl CacheState {
    fn append(&mut self, position: NonZeroU32) {
        if let Some(last) = self.newest {
            self.blocks.get_mut(&last).expect("newest block").newer = Some(position);
        } else {
            self.oldest = Some(position);
        }
        self.newest = Some(position);
    }

    fn lookup(&mut self, position: NonZeroU32) -> Option<Arc<[u8]>> {
        let Some(block) = self.blocks.get_mut(&position) else {
            self.misses += 1;
            return None;
        };
        self.hits += 1;
        let bytes = Arc::clone(&block.bytes);
        // The newest block needs no promotion. Keep its hash bucket
        // read-only when readers repeatedly request that same block.
        if let Some(newer) = block.newer {
            block.newer = None;
            let older = std::mem::replace(&mut block.older, self.newest);
            if let Some(previous) = older {
                self.blocks.get_mut(&previous).expect("older block").newer = Some(newer);
            } else {
                self.oldest = Some(newer);
            }
            self.blocks.get_mut(&newer).expect("newer block").older = older;
            self.append(position);
        }
        Some(bytes)
    }

    fn trim_to(&mut self, target: usize) {
        while self.used > target {
            let position = self.oldest.expect("nonempty cache");
            let block = self.blocks.remove(&position).expect("oldest block");
            self.used -= block.bytes.len();
            self.oldest = block.newer;
            if let Some(next) = block.newer {
                self.blocks.get_mut(&next).expect("newer block").older = None;
            } else {
                self.newest = None;
            }
        }
    }
}

// A least-recently-used cache of verified block bytes. The checkpoint file is
// immutable once its directory is verified, so cached bytes stay correct.
// Keep a contended cache lock away from the read-only checkpoint
// directory and its shared reference count on multi-core readers.
#[repr(align(64))]
#[derive(Default)]
struct BlockCache {
    // Fast-path mirror of `state.limit` so a disabled cache costs one atomic
    // load. Every mutation checks `state.limit` under `state` to stay exact.
    limit: AtomicUsize,
    state: Mutex<CacheState>,
}

impl BlockCache {
    fn lock(&self) -> io::Result<std::sync::MutexGuard<'_, CacheState>> {
        self.state
            .lock()
            .map_err(|_| io::Error::other("checkpoint block cache poisoned"))
    }

    fn get(&self, position: usize) -> io::Result<Option<Arc<[u8]>>> {
        if self.limit.load(Ordering::Acquire) == 0 {
            return Ok(None);
        }
        let mut state = self.lock()?;
        if state.limit == 0 {
            return Ok(None);
        }
        Ok(state.lookup(cache_id(position)))
    }

    fn insert(&self, position: usize, bytes: Arc<[u8]>) -> io::Result<()> {
        if self.limit.load(Ordering::Acquire) < bytes.len() {
            return Ok(());
        }
        let mut state = self.lock()?;
        // Recheck the authoritative limit under the lock so a concurrent
        // limit reduction or rollover invalidation can never be bypassed.
        let limit = state.limit;
        if bytes.len() > limit {
            return Ok(());
        }
        let position = cache_id(position);
        if state.blocks.contains_key(&position) {
            return Ok(());
        }
        state.trim_to(limit - bytes.len());
        state.used += bytes.len();
        let older = state.newest;
        state.append(position);
        state.blocks.insert(
            position,
            CachedBlock {
                bytes,
                older,
                newer: None,
            },
        );
        Ok(())
    }

    fn set_limit(&self, limit: usize) -> io::Result<()> {
        let mut state = self.lock()?;
        state.limit = limit;
        self.limit.store(limit, Ordering::Release);
        state.trim_to(limit);
        Ok(())
    }

    fn status(&self) -> io::Result<CheckpointBlockCacheStatus> {
        let state = self.lock()?;
        Ok(CheckpointBlockCacheStatus {
            limit_bytes: state.limit,
            cached_bytes: state.used,
            cached_blocks: state.blocks.len(),
            hits: state.hits,
            misses: state.misses,
        })
    }
}

pub(crate) struct CheckpointPin(Weak<CheckpointIndex>);

impl CheckpointPin {
    pub(crate) fn is_live(&self) -> bool {
        self.0.strong_count() != 0
    }
}

impl CheckpointIndex {
    fn compare_first_key_prefix(&self, position: usize, key: &[u8]) -> Option<std::cmp::Ordering> {
        // Keep both bounds local to this descriptor. A binary search need
        // not load the preceding block to find the start of this prefix.
        let block = &self.blocks[position];
        let start = block.first_key_start as usize;
        let len = usize::from(block.first_key_len);
        let end = start + len.min(MAX_FIRST_KEY_PREFIX_BYTES);
        compare_key_prefix(&self.first_keys[start..end], len, key)
    }

    fn landmarks(&self, position: usize) -> &[u16] {
        let start = position
            .checked_sub(1)
            .map_or(0, |i| self.blocks[i].landmark_end);
        &self.landmarks[start as usize..self.blocks[position].landmark_end as usize]
    }
}

pub(crate) enum TailAdmission {
    Historical(Option<u64>),
    Writable {
        max_tail_bytes: u64,
        recovery_scan: checkpoint::RecoveryScanLimits,
    },
    Witnessed {
        max_tail_bytes: u64,
        max_total_scan_bytes: Option<u64>,
    },
}

/// The checkpoint index has been authenticated, but the covered log has
/// not. Only the suffix range is available until prefix verification passes.
pub(crate) struct PreparedCheckpoint {
    base: CheckpointView,
    verified: checkpoint::VerifiedCheckpoint,
    log_length: u64,
}

impl PreparedCheckpoint {
    pub(crate) fn live_key_bytes(&self) -> u64 {
        self.verified.key_bytes
    }

    pub(crate) fn suffix(&self) -> (&Log, std::ops::Range<u64>, u64) {
        (
            &self.base.log,
            self.verified.prefix..self.log_length,
            self.base.witnessed_boundary,
        )
    }

    pub(crate) fn verify(mut self) -> io::Result<(CheckpointView, Sha256)> {
        let (covered_log_hash, direct) =
            checkpoint::verify_fixed_log_prefix(&self.base.log, &self.verified)?;
        if self.base.log.len()? != self.log_length {
            return Err(record::invalid_data(
                "log length changed while opening checkpoint view",
            ));
        }
        self.base.verified_prefix_directly = direct;
        Ok((self.base, covered_log_hash))
    }

    /// Like [`Self::verify`] for a checkpoint of a prefix of a log that may
    /// keep growing while it is verified, such as a delta-run fold: the
    /// covered prefix is hashed in full and the log must still contain it.
    pub(crate) fn verify_prefix_of_growing_log(self) -> io::Result<(CheckpointView, Sha256)> {
        let hash = checkpoint::verify_log_prefix(&self.base.log, &self.verified)?;
        if self.base.log.len()? < self.log_length {
            return Err(record::invalid_data(
                "log shrank while opening checkpoint view",
            ));
        }
        Ok((self.base, hash))
    }

    /// The covered log prefix length and its digest from the checkpoint.
    pub(crate) fn covered_prefix(&self) -> (u64, [u8; 32]) {
        (self.base.prefix, self.base.log_digest)
    }

    /// Returns the view without hashing the covered prefix. Each value read
    /// still checks the checksum the authenticated checkpoint records for it.
    /// The caller records that the prefix digest remains to be verified.
    pub(crate) fn defer_prefix(self) -> io::Result<CheckpointView> {
        if self.base.log.len()? != self.log_length {
            return Err(record::invalid_data(
                "log length changed while opening checkpoint view",
            ));
        }
        Ok(self.base)
    }

    // Verify the covered bytes on the final writer descriptor, and bind the
    // suffix to the exact bytes that were replayed via the view's descriptor.
    pub(crate) fn verify_for_adoption(
        self,
        writer: &Log,
        suffix_digest: &[u8; 32],
    ) -> io::Result<CheckpointView> {
        writer.require_same_checkpoint_log(&self.base.log)?;
        checkpoint::bind_replayed_log(
            writer,
            self.verified.prefix,
            self.log_length,
            &self.verified.log_digest,
            suffix_digest,
        )?;
        Ok(self.base)
    }
}

impl CheckpointView {
    /// Opens a historical view without materializing the full key index.
    pub fn open(
        path: impl AsRef<Path>,
        checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
    ) -> io::Result<Self> {
        Self::open_with_limits(
            path,
            checkpoint,
            trusted_digest,
            CheckpointViewLimits::default(),
        )
    }

    /// Opens a view with caller-selected checkpoint file and block-count caps.
    /// Covered log bytes are still fully hashed; these are not total memory,
    /// storage or elapsed-time limits. The caller must reapply limits on reopen.
    pub fn open_with_limits(
        path: impl AsRef<Path>,
        checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
        limits: CheckpointViewLimits,
    ) -> io::Result<Self> {
        Self::open_with_recovery_limits(path, checkpoint, trusted_digest, limits, None)
    }

    /// Opens with an optional whole-log byte limit in addition to the view
    /// limits. An oversized log is rejected before checkpoint verification
    /// hashes its covered prefix. This cap includes any unacknowledged or
    /// later suffix, is reapplied on each open, and is not a time, total
    /// memory or project-disk quota.
    pub fn open_with_recovery_limits(
        path: impl AsRef<Path>,
        checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
        limits: CheckpointViewLimits,
        max_log_bytes: Option<u64>,
    ) -> io::Result<Self> {
        Self::open_using(
            path.as_ref(),
            checkpoint.as_ref(),
            trusted_digest,
            limits,
            max_log_bytes,
            None,
        )
    }

    /// Bound the combined logical scan of the checkpoint and its covered log
    /// prefix. The optional whole-log length cap applies separately. An
    /// oversized scan is rejected before traversing index entries. Metadata,
    /// header probes, physical I/O retries and later reads are separate.
    pub fn open_with_total_recovery_scan_limit(
        path: impl AsRef<Path>,
        checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
        limits: CheckpointViewLimits,
        max_log_bytes: Option<u64>,
        max_total_scan_bytes: u64,
    ) -> io::Result<Self> {
        Self::open_using(
            path.as_ref(),
            checkpoint.as_ref(),
            trusted_digest,
            limits,
            max_log_bytes,
            Some(max_total_scan_bytes),
        )
    }

    fn open_using(
        path: &Path,
        checkpoint: &Path,
        trusted_digest: &[u8; 32],
        limits: CheckpointViewLimits,
        max_log_bytes: Option<u64>,
        max_total_scan_bytes: Option<u64>,
    ) -> io::Result<Self> {
        Self::prepare_shared(
            path,
            checkpoint,
            trusted_digest,
            limits,
            max_log_bytes,
            TailAdmission::Historical(max_total_scan_bytes),
        )?
        .verify()
        .map(|(view, _)| view)
    }

    pub(crate) fn prepare_shared(
        path: &Path,
        checkpoint: &Path,
        trusted_digest: &[u8; 32],
        limits: CheckpointViewLimits,
        max_log_bytes: Option<u64>,
        tail: TailAdmission,
    ) -> io::Result<PreparedCheckpoint> {
        limits.validate()?;
        let lock_file = File::open(path.join("store.lock"))?;
        fs2::FileExt::try_lock_shared(&lock_file)?;
        let lock_file = crate::store_lock::StoreLock::acquired(lock_file);
        lock_file.verify_identity(path)?;
        Self::prepare_locked(
            path,
            checkpoint,
            trusted_digest,
            lock_file,
            limits,
            (max_log_bytes, None),
            tail,
        )
    }

    // The caller owns a shared or exclusive lock for the entire view lifetime.
    pub(crate) fn open_locked_with_limits(
        path: &Path,
        checkpoint: &Path,
        trusted_digest: &[u8; 32],
        lock_file: crate::store_lock::StoreLock,
        limits: impl Into<ViewOptions>,
    ) -> io::Result<Self> {
        Self::prepare_locked(
            path,
            checkpoint,
            trusted_digest,
            lock_file,
            limits,
            (None, None),
            TailAdmission::Historical(None),
        )?
        .verify()
        .map(|(view, _)| view)
    }

    pub(crate) fn prepare_locked(
        path: &Path,
        checkpoint: &Path,
        trusted_digest: &[u8; 32],
        lock_file: crate::store_lock::StoreLock,
        limits: impl Into<ViewOptions>,
        log_limits: (Option<u64>, Option<usize>),
        tail: TailAdmission,
    ) -> io::Result<PreparedCheckpoint> {
        Self::prepare_locked_with_read_limit(
            path,
            checkpoint,
            trusted_digest,
            lock_file,
            limits.into(),
            log_limits,
            tail,
        )
    }

    pub(crate) fn prepare_locked_with_read_limit(
        path: &Path,
        checkpoint: &Path,
        trusted_digest: &[u8; 32],
        lock_file: crate::store_lock::StoreLock,
        options: ViewOptions,
        (max_log_bytes, max_live_keys): (Option<u64>, Option<usize>),
        tail: TailAdmission,
    ) -> io::Result<PreparedCheckpoint> {
        let ViewOptions {
            limits,
            max_checkpoint_read_bytes,
            point_reads,
        } = options;
        limits.validate()?;
        let (mut log, boundary) = Log::open_checkpoint_view(path)?;
        let length = Self::check_log_limit(&log, max_log_bytes)?;
        let (max_tail_bytes, recovery_scan) = match tail {
            TailAdmission::Historical(total_bytes) => (
                None,
                checkpoint::RecoveryScanLimits {
                    total_bytes,
                    prefix_only: true,
                    ..Default::default()
                },
            ),
            TailAdmission::Writable {
                max_tail_bytes,
                recovery_scan,
            } => (Some(max_tail_bytes), recovery_scan),
            TailAdmission::Witnessed {
                max_tail_bytes,
                max_total_scan_bytes,
            } => {
                checkpoint::check_witnessed_length(length, boundary)?;
                (
                    Some(max_tail_bytes),
                    checkpoint::RecoveryScanLimits {
                        total_bytes: max_total_scan_bytes,
                        ..Default::default()
                    },
                )
            }
        };
        let checkpoint = checkpoint::open_index_file(checkpoint)?;
        let file_bytes = checkpoint.metadata()?.len();
        let point_limit = if point_reads {
            point_group_limit(file_bytes, limits.max_blocks)
        } else {
            None
        };
        let aligned = point_limit.is_some();
        let target = if aligned {
            POINT_PAGE
        } else if point_reads {
            MAX_CHECKPOINT_VIEW_BLOCK_BYTES
        } else {
            block_target(requested_block_bytes(), limits, file_bytes)
        };
        let read_budget = max_checkpoint_read_bytes.map(checkpoint::CheckpointReadBudget::new);
        let mut blocks = Vec::new();
        let mut first_keys = Vec::new();
        let mut landmarks = Vec::new();
        let max_landmarks = limits.max_landmarks();
        let max_first_key_bytes = limits.max_first_key_bytes();
        let mut current: Option<BlockBuilder> = None;
        let mut live_size = LiveSize::default();
        let verified = checkpoint::visit_index_file(
            &checkpoint,
            length,
            boundary,
            trusted_digest,
            checkpoint::IndexAdmission {
                max_live_keys,
                max_file_bytes: Some(limits.max_file_bytes),
                max_tail_bytes,
                recovery_scan,
                max_view_blocks: Some(limits.max_blocks),
                read_budget: read_budget.as_ref(),
            },
            |offset, key_len, key, tail, location, inline, previous| {
                let inline = inline.unwrap_or(&[]);
                let size = key_len.len() + key.len() + tail.len() + inline.len();
                if current.as_ref().is_some_and(|block| {
                    block.length + size > target
                        || (aligned
                            && block.offset / POINT_PAGE as u64
                                != (offset + size as u64 - 1) / POINT_PAGE as u64)
                }) {
                    blocks.push(
                        current
                            .take()
                            .expect("current block")
                            .finish(&mut landmarks)?,
                    );
                }
                if current.is_none() {
                    reserve_directory_slot(
                        &mut blocks,
                        point_limit.unwrap_or(limits.max_blocks),
                        file_bytes.saturating_sub(offset),
                        if aligned {
                            MIN_ENTRY_BYTES
                        } else {
                            target - MAX_ENTRY_BYTES
                        },
                        checkpoint::block_limit_error,
                    )?;
                    let separator_len = if aligned && !previous.is_empty() {
                        point_separator_len(previous, key)
                    } else {
                        key.len()
                    };
                    let prefix_len = separator_len.min(MAX_FIRST_KEY_PREFIX_BYTES);
                    reserve_directory_bytes(
                        &mut first_keys,
                        prefix_len,
                        max_first_key_bytes,
                        || {
                            record::invalid_data(
                                "checkpoint block prefix directory exceeds its bounds",
                            )
                        },
                    )?;
                    let first_key_start = u32::try_from(first_keys.len()).map_err(|_| {
                        record::invalid_data("checkpoint block prefix directory overflow")
                    })?;
                    first_keys.extend_from_slice(&key[..prefix_len]);
                    let first_key_len = u16::try_from(separator_len).map_err(|_| {
                        record::invalid_data("checkpoint block key length overflow")
                    })?;
                    current = Some(BlockBuilder {
                        first_key_start,
                        first_key_len,
                        offset,
                        length: 0,
                        digest: Sha256::new(),
                        entries: 0,
                        stride: size,
                    });
                }
                let block = current.as_mut().expect("current block");
                if block.entries != 0 && block.entries % LANDMARK_INTERVAL == 0 {
                    reserve_directory_slot(
                        &mut landmarks,
                        max_landmarks,
                        file_bytes.saturating_sub(offset),
                        MIN_ENTRY_BYTES * LANDMARK_INTERVAL,
                        || record::invalid_data("checkpoint landmark directory exceeds its bounds"),
                    )?;
                    landmarks.push(u16::try_from(block.length).map_err(|_| {
                        record::invalid_data("checkpoint landmark offset overflow")
                    })?);
                }
                if size != block.stride {
                    block.stride = 0;
                }
                block.digest.update(key_len);
                block.digest.update(key);
                block.digest.update(tail);
                block.digest.update(inline);
                block.length += size;
                block.entries += 1;
                live_size = live_size.add(LiveSize::put(key.len(), location.length()));
                Ok(())
            },
        )?;
        if let Some(block) = current {
            blocks.push(block.finish(&mut landmarks)?);
        }
        let length = Self::check_log_limit(&log, max_log_bytes)?;
        if let Some(limit) = max_tail_bytes {
            checkpoint::checked_tail_bytes(length, verified.prefix, limit)?;
        }
        if matches!(tail, TailAdmission::Witnessed { .. }) || length < boundary {
            checkpoint::check_witnessed_length(length, boundary)?;
        }
        recovery_scan.admit(length, verified.prefix, boundary, verified.file_bytes)?;
        let has_tail = length > verified.prefix;
        log.release_view_witness()?;
        let view = Self {
            log: Arc::new(log),
            index: Arc::new(CheckpointIndex {
                live_size,
                point_file: if aligned && blocks.len() > 1 {
                    random_reader(&checkpoint)
                } else {
                    None
                },
                file: checkpoint,
                // Changing pivots can change which truncated separators
                // require a full block read. Preserve bounded rebuild costs.
                radix: if read_budget.is_some() {
                    None
                } else {
                    BlockRadix::build(&blocks, &first_keys)
                },
                blocks,
                first_keys,
                landmarks,
                read_budget,
                cache: BlockCache::default(),
                block_target: target,
            }),
            prefix: verified.prefix,
            log_digest: verified.log_digest,
            keys: live_size.keys,
            peak: verified.peak,
            trusted_digest: *trusted_digest,
            limits,
            has_tail,
            verified_prefix_directly: false,
            witnessed_boundary: boundary,
            _lock_file: Some(lock_file),
        };
        Ok(PreparedCheckpoint {
            base: view,
            verified,
            log_length: length,
        })
    }

    pub(crate) fn check_log_limit(log: &Log, max_log_bytes: Option<u64>) -> io::Result<u64> {
        let length = log.len()?;
        if max_log_bytes.is_some_and(|limit| length > limit) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "checkpoint view whole-log byte limit exceeded",
            ));
        }
        Ok(length)
    }

    /// Number of live keys in this historical checkpoint.
    pub fn len(&self) -> u64 {
        self.keys
    }
    /// Whether this checkpoint contains no live keys.
    pub fn is_empty(&self) -> bool {
        self.keys == 0
    }
    /// Number of bounded index blocks retained in this view's directory.
    pub fn block_count(&self) -> usize {
        self.index.blocks.len()
    }
    /// Byte boundary covered by this checkpoint in the source log.
    pub fn log_boundary(&self) -> u64 {
        self.prefix
    }

    pub(crate) fn log_digest(&self) -> [u8; 32] {
        self.log_digest
    }

    pub(crate) fn historical_peak(&self) -> usize {
        self.peak
    }

    pub(crate) fn checkpoint_pin(&self) -> CheckpointPin {
        CheckpointPin(Arc::downgrade(&self.index))
    }

    // Share ownership of the exclusive lock through a view handoff.
    pub(crate) fn share_store_lock(&self) -> io::Result<crate::store_lock::StoreLock> {
        self._lock_file
            .clone()
            .ok_or_else(|| io::Error::other("snapshot view does not own the store lock"))
    }

    // The caller's snapshot borrows the open store and thus relies on its
    // exclusive lock; leaking a snapshot must not leak an extra lock descriptor.
    /// Length of the checkpoint file (an fstat); `u64::MAX` if unknown so
    /// that quota checks fail closed.
    pub(crate) fn file_bytes(&self) -> u64 {
        self.index.file.metadata().map_or(u64::MAX, |m| m.len())
    }

    pub(crate) fn verified_live_size(&self) -> LiveSize {
        self.index.live_size
    }

    // Warm the file cache after buffered log verification, preserving the
    // per-block read charge and digest check. The directory's live totals
    // were derived from these exact bytes during authenticated open.
    pub(crate) fn recheck_base_blocks(&self) -> io::Result<()> {
        let mut bytes = Vec::new();
        for block in &self.index.blocks {
            self.read_block(&self.index.file, block, &mut bytes)?;
        }
        Ok(())
    }

    pub(crate) fn for_snapshot(&self) -> Self {
        Self {
            log: Arc::clone(&self.log),
            index: Arc::clone(&self.index),
            prefix: self.prefix,
            log_digest: self.log_digest,
            keys: self.keys,
            peak: self.peak,
            trusted_digest: self.trusted_digest,
            limits: self.limits,
            has_tail: self.has_tail,
            verified_prefix_directly: self.verified_prefix_directly,
            witnessed_boundary: self.witnessed_boundary,
            _lock_file: None,
        }
    }

    // Revalidate the original trusted checkpoint and its covered log bytes
    // before deriving another checkpoint from this long-lived view.
    /// Verifies the checkpoint entries and log prefix for rollover, first
    /// admitting `scan` against this view's pinned checkpoint descriptor and
    /// its log length after reading only the checkpoint header.
    ///
    /// `witnessed` replaces the boundary captured at open when the caller has
    /// just verified the witness for the current log length while excluding
    /// writers. Acknowledged appends since open are then charged as one pass.
    pub(crate) fn verify_for_rollover_admitted(
        &self,
        scan: checkpoint::RecoveryScanLimits,
        witnessed: Option<u64>,
        visit_entry: impl FnMut(&[u8]),
    ) -> io::Result<Sha256> {
        let verified = self.verify_checkpoint_entries_admitted(scan, witnessed, visit_entry)?;
        checkpoint::verify_log_prefix(&self.log, &verified)
    }

    // Bounded rebuild separately binds the log to this verified checkpoint
    // and to the suffix bytes consumed during replay.
    pub(crate) fn verify_checkpoint_file(&self) -> io::Result<checkpoint::VerifiedCheckpoint> {
        self.verify_checkpoint_entries(|_| {})
    }

    fn verify_checkpoint_entries(
        &self,
        visit_entry: impl FnMut(&[u8]),
    ) -> io::Result<checkpoint::VerifiedCheckpoint> {
        self.verify_checkpoint_entries_admitted(
            checkpoint::RecoveryScanLimits::default(),
            None,
            visit_entry,
        )
    }

    fn verify_checkpoint_entries_admitted(
        &self,
        scan: checkpoint::RecoveryScanLimits,
        witnessed: Option<u64>,
        mut visit_entry: impl FnMut(&[u8]),
    ) -> io::Result<checkpoint::VerifiedCheckpoint> {
        // A freshly witnessed boundary is never below the one captured at
        // open; otherwise keep the captured boundary and its checks.
        let witnessed_boundary = witnessed
            .filter(|boundary| *boundary >= self.witnessed_boundary)
            .unwrap_or(self.witnessed_boundary);
        let mut count = 0_u64;
        let verified = checkpoint::visit_index_file(
            &self.index.file,
            self.log.len()?,
            witnessed_boundary,
            &self.trusted_digest,
            checkpoint::IndexAdmission {
                max_file_bytes: Some(self.limits.max_file_bytes),
                max_view_blocks: Some(self.limits.max_blocks),
                read_budget: self.index.read_budget.as_ref(),
                recovery_scan: scan,
                ..Default::default()
            },
            |_, _, key, _, _, _, _| {
                count += 1;
                visit_entry(key);
                Ok(())
            },
        )?;
        if verified.prefix != self.prefix
            || verified.peak != self.peak
            || verified.log_digest != self.log_digest
            || count != self.keys
        {
            return Err(record::invalid_data("checkpoint changed since opening"));
        }
        Ok(verified)
    }

    /// Whether the log contained bytes beyond the checkpoint at open time.
    /// Those bytes may include committed or unacknowledged records and are not read by this view.
    pub fn has_log_tail(&self) -> bool {
        self.has_tail
    }

    /// Bytes held by the retained block directory, packed first-key prefixes,
    /// landmark array and optional radix table.
    pub(crate) fn directory_bytes(&self) -> usize {
        self.index.blocks.capacity() * std::mem::size_of::<Block>()
            + self.index.first_keys.capacity()
            + self.index.radix.as_deref().map_or(0, std::mem::size_of_val)
            + self.index.landmarks.capacity() * std::mem::size_of::<u16>()
    }

    /// Sets the verified-block cache limit for this checkpoint, shared by
    /// every view of it. Lowering it evicts least recently used blocks.
    pub(crate) fn block_target(&self) -> usize {
        self.index.block_target
    }

    pub(crate) fn set_block_cache_limit(&self, limit: usize) -> io::Result<()> {
        self.index.cache.set_limit(limit)
    }

    pub(crate) fn block_cache_status(&self) -> io::Result<CheckpointBlockCacheStatus> {
        self.index.cache.status()
    }

    fn read_block(&self, file: &File, block: &Block, bytes: &mut Vec<u8>) -> io::Result<()> {
        if let Some(budget) = &self.index.read_budget {
            budget.charge(u64::from(block.length))?;
        }
        bytes.resize(usize::from(block.length), 0);
        self.fill_verified_block(file, block, bytes)
    }

    fn fill_verified_block(&self, file: &File, block: &Block, bytes: &mut [u8]) -> io::Result<()> {
        debug_assert_eq!(bytes.len(), usize::from(block.length));
        file.read_exact_at(bytes, u64::from(block.offset))?;
        if Sha256::digest(&*bytes).as_slice() != block.digest {
            return Err(record::invalid_data(
                "checkpoint view block checksum mismatch",
            ));
        }
        Ok(())
    }

    /// Reads one key from the historical checkpoint.
    pub fn get(&self, key: &[u8]) -> io::Result<Option<Vec<u8>>> {
        self.get_admitted(key, |_| Ok(()))
    }

    pub(crate) fn get_admitted(
        &self,
        key: &[u8],
        mut admit: impl FnMut(usize) -> io::Result<()>,
    ) -> io::Result<Option<Vec<u8>>> {
        record::validate_key(key)?;
        let mut lookup = self.lookup();
        let (location, inline) = lookup.point_entry(key)?;
        let Some(location) = location else {
            return Ok(None);
        };
        admit(location.length())?;
        match inline {
            Some(bytes) => Ok(Some(bytes.to_vec())),
            None => self.log.read(location).map(Some),
        }
    }

    pub(crate) fn location(&self, key: &[u8]) -> io::Result<Option<ValueLocation>> {
        self.lookup().location(key)
    }

    pub(crate) fn lookup(&self) -> CheckpointLookup<'_> {
        CheckpointLookup {
            view: self,
            position: None,
            bytes: Vec::new(),
            shared: None,
        }
    }

    pub(crate) fn with_point_session<T>(
        &self,
        action: impl FnOnce(&mut CheckpointViewPointSession<'_>) -> io::Result<T>,
    ) -> io::Result<T> {
        let mut session = CheckpointViewPointSession {
            lookup: self.lookup(),
            read_ahead: crate::log::LogReadAhead::new(&self.log),
        };
        action(&mut session)
    }

    /// Scans historical keys in bytewise order using exclusive optional bounds.
    /// Each result is capped by `MAX_SCAN_ENTRIES` and `MAX_SCAN_BYTES`.
    /// Like `get`, scans can use verified inline checkpoint values without
    /// rechecking their log copies. A scan is not a log integrity audit.
    pub fn scan(
        &self,
        after: Option<&[u8]>,
        before: Option<&[u8]>,
        limit: usize,
    ) -> io::Result<Vec<Entry>> {
        self.scan_admitted(after, before, limit, |_, _| true)
    }

    pub(crate) fn scan_admitted(
        &self,
        after: Option<&[u8]>,
        before: Option<&[u8]>,
        limit: usize,
        mut admit: impl FnMut(&[u8], usize) -> bool,
    ) -> io::Result<Vec<Entry>> {
        for key in [after, before].into_iter().flatten() {
            record::validate_key(key)?;
        }
        if limit == 0 || limit > MAX_SCAN_ENTRIES {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "scan limit must be between 1 and 1024",
            ));
        }
        if matches!((after, before), (Some(a), Some(b)) if a >= b) {
            return Ok(Vec::new());
        }
        let mut result = Vec::new();
        let mut size = 0_usize;
        let mut read_ahead = crate::log::LogReadAhead::new(&self.log);
        self.visit_entries_with_peek(after, before, |key, location, inline, peek| {
            let bytes = key.len() + location.length();
            if result.len() == limit
                || size + bytes > MAX_SCAN_BYTES
                || !admit(key, location.length())
            {
                return Ok(ControlFlow::Break(()));
            }
            if let Some(value) = inline {
                size += bytes;
                result.push((key.to_vec(), value.to_vec()));
                return Ok(ControlFlow::Continue(()));
            }
            let remaining = limit - result.len() - 1;
            let value = read_ahead.read_with_peek(location, |push| {
                let mut count = 0;
                peek(&mut |next| {
                    if count >= remaining {
                        return false;
                    }
                    count += 1;
                    push(next)
                });
            })?;
            size += bytes;
            result.push((key.to_vec(), value));
            Ok(ControlFlow::Continue(()))
        })?;
        Ok(result)
    }

    /// A full maintenance pass verifies each block from the file and
    /// reuses one buffer. Do not evict hot point reads or populate a
    /// newly opened cache with the tail of a one-off quota scan.
    pub(crate) fn visit_verified_blocks(
        &self,
        mut visit: impl FnMut(&[u8], ValueLocation, Option<&[u8]>) -> io::Result<()>,
    ) -> io::Result<()> {
        let mut bytes = Vec::new();
        for block in &self.index.blocks {
            self.read_block(&self.index.file, block, &mut bytes)?;
            let mut cursor = BlockCursor::new(&bytes, self.prefix);
            while let Some((key, location, inline)) = cursor.next_entry()? {
                visit(key, location, inline)?;
            }
        }
        Ok(())
    }

    /// Visit verified checkpoint entries without reading their values.
    /// Each borrowed key remains valid only for the duration of the callback.
    pub(crate) fn visit_entries(
        &self,
        after: Option<&[u8]>,
        before: Option<&[u8]>,
        mut visit: impl FnMut(&[u8], ValueLocation) -> io::Result<ControlFlow<()>>,
    ) -> io::Result<()> {
        self.visit_entries_with_peek(after, before, |key, location, _, _| visit(key, location))
    }

    /// Visit verified checkpoint entries while allowing the callback to peek
    /// upcoming value locations in the already-verified current block for
    /// bounded log read-ahead. Stop peeking at an inline value.
    /// Peeking performs no I/O or read-budget charges.
    pub(crate) fn visit_entries_with_peek(
        &self,
        after: Option<&[u8]>,
        before: Option<&[u8]>,
        mut visit: impl FnMut(
            &[u8],
            ValueLocation,
            Option<&[u8]>,
            crate::log::LocationPeek<'_>,
        ) -> io::Result<ControlFlow<()>>,
    ) -> io::Result<()> {
        let mut lookup = self.lookup();
        let mut after = after;
        let start = match after {
            Some(key) => lookup.preceding_block(key)?.unwrap_or(0),
            None => 0,
        };
        for position in start..self.index.blocks.len() {
            let bytes = lookup.block(position)?;
            // Blocks after the first are strictly above the lower bound.
            let lower = after.take();
            // When the next separator is strictly below `before`,
            // every key in this block is strictly below `before` as well.
            let block_before = before.filter(|bound| {
                position + 1 >= self.index.blocks.len()
                    || self.index.compare_first_key_prefix(position + 1, bound)
                        != Some(std::cmp::Ordering::Less)
            });
            let mut cursor = match lower {
                Some(key) => {
                    BlockCursor::at_key(bytes, self.prefix, self.index.landmarks(position), key)?
                }
                None => BlockCursor::new(bytes, self.prefix),
            };
            if lower.is_none() && block_before.is_none() {
                while let Some((key, location, inline)) = cursor.next_entry()? {
                    let mut peek = |push: &mut dyn FnMut(ValueLocation) -> bool| {
                        let mut ahead = cursor.clone();
                        while let Ok(Some((_, next_location, None))) = ahead.next_entry() {
                            if !push(next_location) {
                                break;
                            }
                        }
                    };
                    if visit(key, location, inline, &mut peek)?.is_break() {
                        return Ok(());
                    }
                }
                continue;
            }
            while let Some((key, location, inline)) = cursor.next_entry()? {
                if lower.is_some_and(|bound| key <= bound) {
                    continue;
                }
                if block_before.is_some_and(|bound| key >= bound) {
                    return Ok(());
                }
                let mut peek = |push: &mut dyn FnMut(ValueLocation) -> bool| {
                    let mut ahead = cursor.clone();
                    while let Ok(Some((next_key, next_location, None))) = ahead.next_entry() {
                        if block_before.is_some_and(|bound| next_key >= bound) {
                            break;
                        }
                        if !push(next_location) {
                            break;
                        }
                    }
                };
                if visit(key, location, inline, &mut peek)?.is_break() {
                    return Ok(());
                }
            }
        }
        Ok(())
    }
}

/// One operation's lookup buffer, tied to the verified directory it reads.
pub(crate) struct CheckpointLookup<'a> {
    view: &'a CheckpointView,
    position: Option<usize>,
    bytes: Vec<u8>,
    // A cached block, used instead of `bytes` when set.
    shared: Option<Arc<[u8]>>,
}

impl CheckpointLookup<'_> {
    fn block(&mut self, position: usize) -> io::Result<&[u8]> {
        self.block_from(position, &self.view.index.file)
    }

    fn block_from(&mut self, position: usize, file: &File) -> io::Result<&[u8]> {
        if self.position != Some(position) {
            self.position = None;
            self.shared = None;
            let block = &self.view.index.blocks[position];
            let cache = &self.view.index.cache;
            if let Some(bytes) = cache.get(position)? {
                // A hit reads nothing from the file, but logical read
                // admission is unchanged.
                if let Some(budget) = &self.view.index.read_budget {
                    budget.charge(u64::from(block.length))?;
                }
                self.shared = Some(bytes);
            } else if cache.limit.load(Ordering::Acquire) >= usize::from(block.length) {
                if let Some(budget) = &self.view.index.read_budget {
                    budget.charge(u64::from(block.length))?;
                }
                // Fill the final allocation while uniquely owned. Only share
                // it after verification. Insertion rechecks the current limit.
                let mut bytes: Arc<[u8]> =
                    std::iter::repeat_n(0, usize::from(block.length)).collect();
                self.view.fill_verified_block(
                    file,
                    block,
                    Arc::get_mut(&mut bytes).expect("fresh block"),
                )?;
                cache.insert(position, Arc::clone(&bytes))?;
                self.shared = Some(bytes);
            } else {
                self.view.read_block(file, block, &mut self.bytes)?;
            }
            self.position = Some(position);
        }
        Ok(self.shared.as_deref().unwrap_or(&self.bytes))
    }

    fn preceding_block(&mut self, key: &[u8]) -> io::Result<Option<usize>> {
        let view = self.view;
        let (mut low, mut high) = view
            .index
            .radix
            .as_ref()
            .map_or((0, view.index.blocks.len()), |radix| {
                radix.bounds(&view.index.first_keys, key)
            });
        while low < high {
            let middle = low + (high - low) / 2;
            // The directory prefix is verified on open. An inconclusive
            // comparison uses the complete checked block.
            let comparison = match view.index.compare_first_key_prefix(middle, key) {
                Some(comparison) => comparison,
                None => {
                    let mut cursor = BlockCursor::new(self.block(middle)?, view.prefix);
                    let (first, _) = cursor
                        .next()?
                        .ok_or_else(|| record::invalid_data("empty checkpoint index block"))?;
                    first.cmp(key)
                }
            };
            match comparison {
                std::cmp::Ordering::Greater => high = middle,
                // Block separators are strictly increasing, so no later
                // block can contain this key.
                std::cmp::Ordering::Equal => return Ok(Some(middle)),
                std::cmp::Ordering::Less => low = middle + 1,
            }
        }
        Ok(low.checked_sub(1))
    }

    /// Borrow verified inline bytes until the next lookup. Missing keys have
    /// neither a location nor bytes. Even location-only calls check the CRC.
    pub(crate) fn point_entry(
        &mut self,
        key: &[u8],
    ) -> io::Result<(Option<ValueLocation>, Option<&[u8]>)> {
        let Some(position) = self.preceding_block(key)? else {
            return Ok((None, None));
        };
        let view = self.view;
        let landmarks = view.index.landmarks(position);
        let file = view.index.point_file.as_ref().unwrap_or(&view.index.file);
        let cursor = BlockCursor::at_key(
            self.block_from(position, file)?,
            view.prefix,
            landmarks,
            key,
        )?;
        Ok(match cursor.find(key)? {
            Some((_, location, inline)) => (Some(location), inline),
            None => (None, None),
        })
    }

    pub(crate) fn location(&mut self, key: &[u8]) -> io::Result<Option<ValueLocation>> {
        Ok(self.point_entry(key)?.0)
    }

    /// Searches only the block already loaded and verified in this lookup
    /// buffer, performing no I/O, cache access, or read-budget accounting.
    /// Only hint log-backed values. A cached location without its inline
    /// bytes would send a later point read to the log.
    pub(crate) fn log_location_if_loaded(&self, key: &[u8]) -> Option<ValueLocation> {
        let position = self.position?;
        if self.view.index.compare_first_key_prefix(position, key)
            == Some(std::cmp::Ordering::Greater)
        {
            return None;
        }
        if position + 1 < self.view.index.blocks.len()
            && matches!(
                self.view.index.compare_first_key_prefix(position + 1, key),
                Some(std::cmp::Ordering::Less | std::cmp::Ordering::Equal)
            )
        {
            return None;
        }
        let bytes = self.shared.as_deref().unwrap_or(&self.bytes);
        let landmarks = self.view.index.landmarks(position);
        let cursor = BlockCursor::at_key(bytes, self.view.prefix, landmarks, key).ok()?;
        let (_, location, inline) = cursor.find(key).ok()??;
        inline.is_none().then_some(location)
    }
}

pub(crate) struct CheckpointViewPointSession<'a> {
    lookup: CheckpointLookup<'a>,
    read_ahead: crate::log::LogReadAhead<'a>,
}

impl CheckpointViewPointSession<'_> {
    pub(crate) fn get_admitted_with_peek(
        &mut self,
        key: &[u8],
        mut admit: impl FnMut(usize) -> io::Result<()>,
        peek_keys: impl FnOnce(&mut dyn FnMut(&[u8]) -> bool),
    ) -> io::Result<Option<Vec<u8>>> {
        record::validate_key(key)?;
        let (location, inline) = self.lookup.point_entry(key)?;
        let Some(location) = location else {
            return Ok(None);
        };
        admit(location.length())?;
        if let Some(bytes) = inline {
            return Ok(Some(bytes.to_vec()));
        }
        let value = self.read_ahead.read_with_peek(location, |push| {
            peek_keys(&mut |next_key| {
                if let Some(next_loc) = self.lookup.log_location_if_loaded(next_key) {
                    push(next_loc)
                } else {
                    true
                }
            });
        })?;
        Ok(Some(value))
    }
}

/// A block entry: key, value location and the inline value, if stored.
type BlockEntry<'a> = (&'a [u8], ValueLocation, Option<&'a [u8]>);

#[derive(Clone)]
struct BlockCursor<'a> {
    bytes: &'a [u8],
    offset: usize,
    prefix: u64,
}
impl<'a> BlockCursor<'a> {
    fn new(bytes: &'a [u8], prefix: u64) -> Self {
        Self {
            bytes,
            offset: 0,
            prefix,
        }
    }
    fn at(bytes: &'a [u8], prefix: u64, offset: usize) -> Self {
        Self {
            bytes,
            offset,
            prefix,
        }
    }
    // Opening the view validates entries and their inline CRCs. Callers use
    // landmarks only on blocks authenticated against that verified directory.
    fn at_key(bytes: &'a [u8], prefix: u64, landmarks: &[u16], key: &[u8]) -> io::Result<Self> {
        let mut low = 0;
        if let &[tag] = landmarks {
            if tag & STRIDE_TAG != 0 {
                let stride = usize::from(tag ^ STRIDE_TAG);
                if stride < MIN_ENTRY_BYTES || bytes.len() % stride != 0 {
                    return Err(record::invalid_data("invalid checkpoint block stride"));
                }
                let mut high = bytes.len() / stride;
                while low < high {
                    let middle = low + (high - low) / 2;
                    let start = middle * stride;
                    let candidate = Self::key_at(bytes, start)?.0;
                    // Equal encoded strides can hide different key lengths
                    // when values are inline. Check both lengths before using
                    // a big-endian comparison. A 16-byte service key has
                    // one extra namespace byte, which must sort first.
                    let order = match (candidate.try_into(), key.try_into()) {
                        (Ok(a), Ok(b)) => u128::from_be_bytes(a).cmp(&u128::from_be_bytes(b)),
                        _ if candidate.len() == 17 && key.len() == 17 => {
                            candidate[0].cmp(&key[0]).then_with(|| {
                                let a = u128::from_be_bytes(
                                    candidate[1..].try_into().expect("checked 17-byte key"),
                                );
                                let b = u128::from_be_bytes(
                                    key[1..].try_into().expect("checked 17-byte key"),
                                );
                                a.cmp(&b)
                            })
                        }
                        _ => candidate.cmp(key),
                    };
                    match order {
                        std::cmp::Ordering::Less => low = middle + 1,
                        std::cmp::Ordering::Greater => high = middle,
                        std::cmp::Ordering::Equal => return Ok(Self::at(bytes, prefix, start)),
                    }
                }
                return Ok(Self::at(bytes, prefix, low * stride));
            }
        }
        let mut high = landmarks.len();
        let mut lower_key_end = None;
        while low < high {
            let middle = low + (high - low) / 2;
            let start = usize::from(landmarks[middle]);
            if start == bytes.len() {
                return Err(record::invalid_data("empty checkpoint landmark"));
            }
            let (candidate, key_end) = Self::key_at(bytes, start)?;
            match candidate.cmp(key) {
                std::cmp::Ordering::Greater => high = middle,
                std::cmp::Ordering::Equal => return Ok(Self::at(bytes, prefix, start)),
                std::cmp::Ordering::Less => {
                    lower_key_end = Some(key_end);
                    low = middle + 1;
                }
            }
        }
        // Only the final lower landmark needs its entry length. The caller
        // uses next_entry to fully decode and check any value it returns.
        let Some(key_end) = lower_key_end else {
            return Ok(Self::new(bytes, prefix));
        };
        Ok(Self::at(bytes, prefix, Self::past_entry(bytes, key_end)?))
    }

    // Like landmark seeks, point probes only run on authenticated blocks.
    // Walk past smaller keys without decoding their locations or rechecking
    // unrelated inline payloads. Fully validate the entry on an exact match.
    fn find(mut self, target: &[u8]) -> io::Result<Option<BlockEntry<'a>>> {
        while self.offset < self.bytes.len() {
            let (key, end) = Self::key_at(self.bytes, self.offset)?;
            match key.cmp(target) {
                std::cmp::Ordering::Less => self.offset = Self::past_entry(self.bytes, end)?,
                std::cmp::Ordering::Equal => return self.decode_entry(key, end).map(Some),
                std::cmp::Ordering::Greater => break,
            }
        }
        Ok(None)
    }

    #[inline(always)]
    fn past_entry(bytes: &[u8], key_end: usize) -> io::Result<usize> {
        let raw_length = u32::from_le_bytes(
            bytes[key_end + 8..key_end + 12]
                .try_into()
                .expect("four bytes"),
        );
        let (length, is_inline) = checkpoint::decode_value_length(raw_length)?;
        let offset = key_end + 16 + if is_inline { length } else { 0 };
        if offset > bytes.len() {
            return Err(record::invalid_data("truncated checkpoint block"));
        }
        Ok(offset)
    }

    #[inline(always)]
    fn key_at(bytes: &'a [u8], pos: usize) -> io::Result<(&'a [u8], usize)> {
        if bytes.len().saturating_sub(pos) < checkpoint::ENTRY_FIXED_BYTES as usize {
            return Err(record::invalid_data("truncated checkpoint block"));
        }
        let key_len = u16::from_le_bytes([bytes[pos], bytes[pos + 1]]) as usize;
        if key_len == 0 || key_len > record::MAX_KEY {
            return Err(record::invalid_data("invalid checkpoint block key length"));
        }
        let key_start = pos + 2;
        let key_end = key_start + key_len;
        if key_end + 16 > bytes.len() {
            return Err(record::invalid_data("truncated checkpoint block"));
        }
        Ok((&bytes[key_start..key_end], key_end))
    }

    #[inline(always)]
    fn next(&mut self) -> io::Result<Option<(&'a [u8], ValueLocation)>> {
        Ok(self.next_entry()?.map(|(key, location, _)| (key, location)))
    }

    /// The next entry with its inline value, if the entry stores one. Blocks
    /// are verified against the directory built from a verified file, where
    /// inline values occur only in `EMDAIDX2`; each inline value is checked
    /// against its checksum again, and a mismatch is an error.
    #[inline(always)]
    fn next_entry(&mut self) -> io::Result<Option<BlockEntry<'a>>> {
        if self.offset == self.bytes.len() {
            return Ok(None);
        }
        let (key, key_end) = Self::key_at(self.bytes, self.offset)?;
        self.decode_entry(key, key_end).map(Some)
    }

    #[inline(always)]
    fn decode_entry(&mut self, key: &'a [u8], key_end: usize) -> io::Result<BlockEntry<'a>> {
        let end = key_end + 16;
        let tail = &self.bytes[key_end..end];
        let offset = u64::from_le_bytes(tail[..8].try_into().expect("eight bytes"));
        let raw_length = u32::from_le_bytes(tail[8..12].try_into().expect("four bytes"));
        let (length, is_inline) = checkpoint::decode_value_length(raw_length)?;
        let checksum = u32::from_le_bytes(tail[12..16].try_into().expect("four bytes"));
        if length > record::MAX_VALUE
            || offset < crate::witness::LOG_HEADER_SIZE as u64
            || offset
                .checked_add(length as u64)
                .is_none_or(|end| end > self.prefix)
        {
            return Err(record::invalid_data(
                "checkpoint block location outside log prefix",
            ));
        }
        let mut end = end;
        let inline = if is_inline {
            let value_end = end + length;
            if value_end > self.bytes.len() {
                return Err(record::invalid_data("truncated checkpoint block"));
            }
            let value = &self.bytes[end..value_end];
            if crate::record::crc32_ieee(value) != checksum {
                return Err(record::invalid_data(
                    "checkpoint inline value checksum mismatch",
                ));
            }
            end = value_end;
            Some(value)
        } else {
            None
        };
        self.offset = end;
        Ok((key, ValueLocation::new(offset, length, checksum), inline))
    }
}

#[cfg(test)]
mod cache_tests;

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn point_groups_preserve_crossings_fallback_and_verification() {
        use std::os::unix::fs::FileExt;
        let tmp = tempfile::tempdir().unwrap();
        let path = tmp.path().join("store");
        let file = tmp.path().join("base");
        let store = crate::Store::open(&path).unwrap();
        let keys: Vec<_> = (0..600u16)
            .map(|i| {
                let mut k = vec![0; 260 + usize::from(i) % 765];
                let end = k.len();
                k[end - 2..].copy_from_slice(&i.to_be_bytes());
                k
            })
            .collect();
        let ops: Vec<_> = keys
            .iter()
            .map(|k| crate::BatchOperation::Put { key: k, value: k })
            .collect();
        store.write_batch(&ops).unwrap();
        let digest = store.checkpoint_to(&file).unwrap();
        store.close_private_store().unwrap();
        let open = |limits| {
            let original = CheckpointView::open(&path, &file, &digest).unwrap();
            CheckpointView::open_locked_with_limits(
                &path,
                &file,
                &digest,
                original.share_store_lock().unwrap(),
                ViewOptions {
                    limits,
                    point_reads: true,
                    max_checkpoint_read_bytes: None,
                },
            )
            .unwrap()
        };
        let view = open(Default::default());
        let pages = file.metadata().unwrap().len().div_ceil(4096) as usize;
        assert!(view.block_count() > pages && view.block_count() <= pages * 2);
        let mut crossing = 0;
        for b in &view.index.blocks {
            if u64::from(b.offset) / 4096 != (u64::from(b.offset) + u64::from(b.length) - 1) / 4096
            {
                crossing += 1;
                let mut block = Vec::new();
                view.read_block(&view.index.file, b, &mut block).unwrap();
                let mut it = BlockCursor::new(&block, view.prefix);
                assert!(it.next_entry().unwrap().is_some());
                assert!(it.next_entry().unwrap().is_none());
            }
        }
        assert!(crossing > 20);
        for k in &keys {
            assert_eq!(view.get(k).unwrap().as_ref(), Some(k));
        }
        let n = view.block_count();
        let mut fallback = view;
        Arc::get_mut(&mut fallback.index).unwrap().point_file = None;
        fallback.set_block_cache_limit(0).unwrap();
        for k in &keys {
            assert_eq!(fallback.get(k).unwrap().as_ref(), Some(k));
        }
        drop(fallback);
        let limits = CheckpointViewLimits {
            max_blocks: pages * 2 - 1,
            ..Default::default()
        };
        let view = open(limits);
        assert!(view.block_count() < n);
        assert_eq!(view.scan(None, None, 1024).unwrap().len(), keys.len());
        drop(view);
        let view = open(Default::default());
        view.set_block_cache_limit(0).unwrap();
        let b = view
            .index
            .blocks
            .iter()
            .find(|b| {
                u64::from(b.offset) / 4096 != (u64::from(b.offset) + u64::from(b.length) - 1) / 4096
            })
            .unwrap();
        let mut bytes = Vec::new();
        view.read_block(&view.index.file, b, &mut bytes).unwrap();
        let first = BlockCursor::new(&bytes, view.prefix)
            .next_entry()
            .unwrap()
            .unwrap()
            .0;
        let disk = std::fs::OpenOptions::new().write(true).open(&file).unwrap();
        disk.write_all_at(&[first[0] ^ 1], u64::from(b.offset) + 2)
            .unwrap();
        assert_eq!(
            view.get(first).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
        assert_eq!(
            view.scan(None, None, 1024).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
    }

    #[test]
    fn radix_bounds_preserve_predecessors_across_shared_prefixes_and_empty_buckets() {
        for shared in [0, 1, 255, 256, 257] {
            let prefix = vec![0x77; shared];
            let mut blocks = Vec::new();
            let mut packed = Vec::new();
            let mut keys = Vec::new();
            for bucket in [0, 17, 33, 255] {
                for n in 0..128u8 {
                    let mut key = prefix.clone();
                    key.extend([bucket, 2 * n]);
                    blocks.push(Block {
                        first_key_start: packed.len() as u32,
                        first_key_len: key.len() as u16,
                        offset: 0,
                        length: 0,
                        digest: [0; 32],
                        landmark_end: 0,
                    });
                    packed.extend_from_slice(&key[..key.len().min(MAX_FIRST_KEY_PREFIX_BYTES)]);
                    keys.push(key);
                }
            }
            assert!(BlockRadix::build(&blocks[..511], &packed).is_none());
            let radix = BlockRadix::build(&blocks, &packed);
            if shared >= 256 {
                assert!(radix.is_none());
                continue;
            }
            let radix = radix.unwrap();
            assert_eq!(radix.shared, shared);
            let check = |key: &[u8]| {
                let (lo, hi) = radix.bounds(&packed, key);
                let pred = |k: &Vec<u8>| k.as_slice() <= key;
                assert_eq!(
                    lo + keys[lo..hi].partition_point(pred),
                    keys.partition_point(pred)
                );
            };
            check(&[]);
            check(&prefix);
            check(&[0; 300]);
            check(&[255; 300]);
            for byte in 0..=255 {
                let mut probe = prefix.clone();
                probe.push(byte);
                check(&probe);
                for tail in [0, 1, 128, 254, 255] {
                    probe.push(tail);
                    check(&probe);
                    probe.pop();
                }
            }
            for key in &keys {
                check(key);
            }
        }
    }

    #[test]
    fn point_separators_handle_prefixes_and_fallback_at_256_bytes() {
        for common in [1, 2, 16, 255, 256, 257, 1022] {
            let mut previous = vec![0xff; common];
            let mut first = previous.clone();
            first.extend_from_slice(&[0, 0xff]);
            for byte in [0, 0xff] {
                first[common] = byte;
                if byte != 0 {
                    previous.push(0xfe);
                }
                let len = point_separator_len(&previous, &first);
                assert_eq!(
                    len,
                    if common < 256 {
                        common + 1
                    } else {
                        first.len()
                    }
                );
                assert!(previous.as_slice() < &first[..len]);
            }
        }
    }

    #[test]
    fn point_separator_gaps_preserve_exclusive_ranges_and_verify_selected_block() {
        let tmp = tempfile::tempdir().unwrap();
        let path = tmp.path().join("store");
        let file = tmp.path().join("base");
        let store = crate::Store::open(&path).unwrap();
        let keys: Vec<_> = (0..18000u16)
            .map(|i| {
                let mut key = vec![b'K'];
                key.extend((i * 2).to_be_bytes());
                key.extend_from_slice(&[0xff; 64]);
                key
            })
            .collect();
        let ops: Vec<_> = keys
            .iter()
            .map(|k| crate::BatchOperation::Put { key: k, value: k })
            .collect();
        for batch in ops.chunks(1000) {
            store.write_batch(batch).unwrap();
        }
        let digest = store.checkpoint_to(&file).unwrap();
        store.close_private_store().unwrap();
        let original = CheckpointView::open(&path, &file, &digest).unwrap();
        let view = CheckpointView::open_locked_with_limits(
            &path,
            &file,
            &digest,
            original.share_store_lock().unwrap(),
            ViewOptions {
                point_reads: true,
                ..CheckpointViewLimits::default().into()
            },
        )
        .unwrap();
        view.set_block_cache_limit(0).unwrap();
        let index = &view.index;
        let pages = file.metadata().unwrap().len().div_ceil(POINT_PAGE as u64);
        assert!(index.blocks.capacity() <= 2 * pages as usize);
        assert_eq!(index.radix.as_ref().unwrap().shared, 1);
        let mut bytes = Vec::new();
        for block in &index.blocks[1..] {
            view.read_block(&index.file, block, &mut bytes).unwrap();
            let first = BlockCursor::new(&bytes, view.prefix)
                .next()
                .unwrap()
                .unwrap()
                .0;
            let pos = keys.binary_search_by(|k| k.as_slice().cmp(first)).unwrap();
            let start = block.first_key_start as usize;
            let sep = &index.first_keys[start..start + usize::from(block.first_key_len)];
            let last = &keys[pos - 1];
            assert!(last.as_slice() < sep && sep < first);
            let mut below = last.clone();
            below.push(0);
            let mut above = sep.to_vec();
            above.push(0);
            for gap in [below.as_slice(), sep, &above] {
                assert!(last.as_slice() < gap && gap < first);
                assert_eq!(view.get(gap).unwrap(), None);
                assert_eq!(view.scan(Some(gap), None, 1).unwrap()[0].0, first);
                assert_eq!(view.scan(Some(last), Some(gap), 2).unwrap(), vec![]);
                assert_eq!(
                    view.scan(Some(&keys[pos - 2]), Some(gap), 2).unwrap(),
                    vec![(last.clone(), last.clone())]
                );
                assert_eq!(view.scan(Some(gap), Some(first), 2).unwrap(), vec![]);
            }
            assert_eq!(view.get(first).unwrap().unwrap(), first);
        }
        let block = &index.blocks[1];
        let start = block.first_key_start as usize;
        let sep = &index.first_keys[start..start + usize::from(block.first_key_len)];
        let disk = std::fs::OpenOptions::new().write(true).open(&file).unwrap();
        disk.write_all_at(&[0], u64::from(block.offset)).unwrap();
        assert_eq!(
            view.get(sep).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
    }

    #[test]
    fn point_groups_limit_directory_expansion() {
        let max = 128 << 20;
        assert_eq!(
            point_group_limit(max, MAX_CHECKPOINT_VIEW_BLOCKS),
            Some(MAX_POINT_BLOCKS)
        );
        assert_eq!(point_group_limit(max + 1, MAX_CHECKPOINT_VIEW_BLOCKS), None);
        assert_eq!(point_group_limit(max, MAX_POINT_BLOCKS - 1), None);
    }

    #[test]
    fn compact_directory_covers_the_final_full_block_without_truncation() {
        assert!(std::mem::size_of::<Block>() <= 48);
        let make = |offset, length| BlockBuilder {
            first_key_start: 0,
            first_key_len: 1,
            offset,
            length,
            digest: Sha256::new(),
            entries: 1,
            stride: 0,
        };
        let last_start =
            checkpoint::HEADER_BYTES + (1_u64 << 32) - MAX_CHECKPOINT_VIEW_BLOCK_BYTES as u64;
        let full = make(last_start, MAX_CHECKPOINT_VIEW_BLOCK_BYTES)
            .finish(&mut Vec::new())
            .unwrap();
        assert_eq!(usize::from(full.length), MAX_CHECKPOINT_VIEW_BLOCK_BYTES);
        assert_eq!(u64::from(full.offset), last_start);
        let end = u64::from(full.offset) + u64::from(full.length);
        assert_eq!(end, checkpoint::HEADER_BYTES + (1_u64 << 32));
        for offset in [u64::from(u32::MAX) + 1, 1 << 33, u64::MAX] {
            assert!(matches!(
                make(offset, MIN_ENTRY_BYTES).finish(&mut Vec::new()),
                Err(e) if e.kind() == io::ErrorKind::InvalidData
            ));
        }
        assert!(matches!(
            make(checkpoint::HEADER_BYTES, usize::from(u16::MAX) + 1).finish(&mut Vec::new()),
            Err(e) if e.kind() == io::ErrorKind::InvalidData
        ));
    }

    #[test]
    fn packed_landmarks_preserve_lookups_and_avoid_overreserving_blocks() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join("store");
        let checkpoint = root.path().join("index");
        let keys = (0_u16..145)
            .map(|number| {
                let mut key = vec![0; 1_000];
                key[..2].copy_from_slice(&number.to_be_bytes());
                key
            })
            .collect::<Vec<_>>();
        let operations = keys
            .iter()
            .map(|key| crate::BatchOperation::Put { key, value: b"v" })
            .collect::<Vec<_>>();
        let store = crate::Store::open(&path).unwrap();
        store.write_batch(&operations).unwrap();
        let digest = store.checkpoint_to(&checkpoint).unwrap();
        store.close_private_store().unwrap();
        let limits = CheckpointViewLimits {
            max_file_bytes: std::fs::metadata(&checkpoint).unwrap().len(),
            max_blocks: 5,
        };
        // Even with a generous limit the fifth block should not double
        // the retained directory from four slots to eight.
        let roomy = CheckpointView::open_with_limits(
            &path,
            &checkpoint,
            &digest,
            CheckpointViewLimits {
                max_blocks: 8,
                ..limits
            },
        )
        .unwrap();
        assert_eq!(roomy.index.blocks.capacity(), 5);
        drop(roomy);
        let view = CheckpointView::open_with_limits(&path, &checkpoint, &digest, limits).unwrap();
        assert_eq!(view.block_count(), 5);
        assert!(view.index.blocks.capacity() <= limits.max_blocks);
        assert!(view.index.first_keys.capacity() <= limits.max_first_key_bytes());
        assert_eq!(view.index.landmarks, vec![16 * 1_018; 5]);
        assert!(view.index.landmarks.capacity() <= limits.max_landmarks());

        // An exact landmark remains readable. A key just above it should
        // start at the next entry, without decoding the landmark twice.
        let mut lookup = view.lookup();
        let block = lookup.block(0).unwrap();
        let landmarks = view.index.landmarks(0);
        let mut between = keys[16].clone();
        between.push(0);
        for (target, expected) in [(&keys[16], &keys[16]), (&between, &keys[17])] {
            let mut cursor = BlockCursor::at_key(block, view.prefix, landmarks, target).unwrap();
            assert_eq!(cursor.next().unwrap().unwrap().0, expected.as_slice());
        }

        for key in &keys {
            assert_eq!(view.get(key).unwrap().as_deref(), Some(b"v".as_slice()));
        }
        assert_eq!(view.get(&between).unwrap(), None);
        assert_eq!(
            view.scan(Some(&keys[16]), Some(&keys[18]), 3).unwrap(),
            vec![(keys[17].clone(), b"v".to_vec())]
        );
        let scan = view.scan(Some(&keys[30]), Some(&keys[66]), 100).unwrap();
        assert_eq!(
            scan.into_iter().map(|(key, _)| key).collect::<Vec<_>>(),
            keys[31..66]
        );
    }

    #[test]
    fn fixed_stride_seeks_match_slice_order_across_all_bytes() {
        check_stride_order::<16>();
        check_stride_order::<17>();
    }

    fn check_stride_order<const N: usize>() {
        let stride = (N + 18) as u16;
        let mut keys = vec![[0; N], [0xff; N]];
        for position in 0..N {
            for byte in [1, 0x7f, 0x80, 0xff] {
                let mut key = [0; N];
                key[position] = byte;
                keys.push(key);
            }
        }
        keys.sort_unstable();
        let mut bytes = Vec::new();
        for key in &keys {
            bytes.extend_from_slice(&(N as u16).to_le_bytes());
            bytes.extend_from_slice(key);
            bytes.extend_from_slice(&[0; 16]); // Seek only, no payload decoding.
        }
        for key in &keys {
            let mut longer = key.to_vec();
            longer.push(0);
            let mut neighbor = *key;
            neighbor[N - 1] ^= 2;
            for target in [&key[..N - 1], key.as_slice(), &longer, &neighbor] {
                let pos = keys.partition_point(|k| k.as_slice() < target);
                let cursor =
                    BlockCursor::at_key(&bytes, 0, &[STRIDE_TAG | stride], target).unwrap();
                assert_eq!(cursor.offset, pos * usize::from(stride));
            }
        }
    }

    #[test]
    fn fixed_stride_blocks_bracket_a_late_width_change() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join("store");
        let file = root.path().join("checkpoint");
        let entries = requested_block_bytes() / 64;
        // Only the last entry of block two changes width. Its earlier
        // landmarks must survive compression of both adjacent blocks.
        let keys: Vec<_> = (0..3 * entries)
            .map(|i| {
                let mut key = vec![0; if i == 2 * entries - 1 { 45 } else { 46 }];
                key[..4].copy_from_slice(&(i as u32 * 2).to_be_bytes());
                key
            })
            .collect();
        let store = crate::Store::open(&path).unwrap();
        for chunk in keys.chunks(256) {
            let ops: Vec<_> = chunk
                .iter()
                .map(|key| crate::BatchOperation::Put { key, value: key })
                .collect();
            store.write_batch(&ops).unwrap();
        }
        let digest = store.checkpoint_to(&file).unwrap();
        store.close_private_store().unwrap();
        let view = CheckpointView::open(&path, &file, &digest).unwrap();
        assert_eq!(view.block_count(), 3);
        assert_eq!(view.index.landmarks(0), &[STRIDE_TAG | 64]);
        assert_eq!(view.index.landmarks(2), &[STRIDE_TAG | 64]);
        let offsets: Vec<_> = (LANDMARK_INTERVAL..entries)
            .step_by(LANDMARK_INTERVAL)
            .map(|i| (64 * i) as u16)
            .collect();
        assert_eq!(view.index.landmarks(1), offsets);
        for (i, key) in keys.iter().enumerate() {
            assert_eq!(view.get(key).unwrap().as_ref(), Some(key));
            let mut gap = key.clone();
            gap.push(0);
            assert_eq!(view.get(&gap).unwrap(), None);
            for lower in [key, &gap] {
                let end = (i + 4).min(keys.len());
                let found = view
                    .scan(Some(lower), keys.get(end).map(Vec::as_slice), 4)
                    .unwrap();
                assert_eq!(found.len(), end - i - 1);
                for ((k, v), expected) in found.iter().zip(&keys[i + 1..end]) {
                    assert_eq!(k, expected);
                    assert_eq!(v, expected);
                }
            }
        }

        // Corrupt a different key in the last entry of the first block.
        // Even a hit at the first key must verify the complete block.
        view.set_block_cache_limit(0).unwrap();
        let first = &view.index.blocks[0];
        let last_key = u64::from(first.offset) + u64::from(first.length) - 64 + 2;
        let disk = std::fs::OpenOptions::new().write(true).open(&file).unwrap();
        disk.write_all_at(&[keys[entries - 1][0] ^ 1], last_key)
            .unwrap();
        assert_eq!(
            view.get(&keys[0]).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
    }

    #[test]
    fn stride_search_checks_returned_inline_bytes() {
        let mut bytes = Vec::new();
        let offset = crate::witness::LOG_HEADER_SIZE as u64;
        for i in 0_u8..64 {
            bytes.extend_from_slice(&1_u16.to_le_bytes());
            bytes.push(i);
            bytes.extend_from_slice(&offset.to_le_bytes());
            bytes.extend_from_slice(&((1_u32 << 31) | 1).to_le_bytes());
            bytes.extend_from_slice(&record::crc32_ieee(&[i]).to_le_bytes());
            bytes.push(i);
        }
        let probe = |data: &[u8], width| {
            let key = [63];
            let cursor = BlockCursor::at_key(data, offset + 1, &[STRIDE_TAG | width], &key)?;
            cursor.find(&key).map(|entry| entry.unwrap().2.unwrap()[0])
        };
        assert_eq!(probe(&bytes, 20).unwrap(), 63);
        *bytes.last_mut().unwrap() ^= 1;
        for width in [0, 20, 21] {
            assert_eq!(
                probe(&bytes, width).unwrap_err().kind(),
                io::ErrorKind::InvalidData
            );
        }
    }

    #[test]
    fn point_probe_rejects_truncated_intermediate_entries() {
        let offset = crate::witness::LOG_HEADER_SIZE as u64;
        let value = [0x5a; 64];
        let mut block = Vec::new();
        block.extend_from_slice(&1_u16.to_le_bytes());
        block.push(b'a');
        block.extend_from_slice(&offset.to_le_bytes());
        block.extend_from_slice(&(64_u32 | (1 << 31)).to_le_bytes());
        block.extend_from_slice(&record::crc32_ieee(&value).to_le_bytes());
        block.extend_from_slice(&value);
        let probe = |bytes: &[u8]| {
            BlockCursor::new(bytes, offset + 64)
                .find(b"b")
                .map(|entry| entry.is_some())
        };
        assert!(!probe(&block).unwrap());
        for cut in 1..block.len() {
            assert_eq!(
                probe(&block[..cut]).unwrap_err().kind(),
                io::ErrorKind::InvalidData,
            );
        }
        block[11..15].copy_from_slice(&(1025_u32 | (1 << 31)).to_le_bytes());
        assert_eq!(
            probe(&block).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
    }

    #[test]
    fn landmark_seek_matches_linear_decode_for_mixed_entries() {
        let mut bytes = Vec::new();
        let mut landmarks = Vec::new();
        let log_offset = crate::witness::LOG_HEADER_SIZE as u64;
        let prefix = log_offset + 32;
        let value = [0x6a; 32];
        for index in 0..=3 * LANDMARK_INTERVAL {
            if index != 0 && index % LANDMARK_INTERVAL == 0 {
                landmarks.push(u16::try_from(bytes.len()).unwrap());
            }
            let key = u16::try_from(2 * (index + 1)).unwrap().to_be_bytes();
            let inline = index % 3 != 2;
            let value = if inline {
                &value[..index % 24]
            } else {
                &value[..]
            };
            let raw_length = value.len() as u32 | if inline { 1 << 31 } else { 0 };
            bytes.extend_from_slice(&2_u16.to_le_bytes());
            bytes.extend_from_slice(&key);
            bytes.extend_from_slice(&log_offset.to_le_bytes());
            bytes.extend_from_slice(&raw_length.to_le_bytes());
            bytes.extend_from_slice(&record::crc32_ieee(value).to_le_bytes());
            if inline {
                bytes.extend_from_slice(value);
            }
        }

        let mut linear = BlockCursor::new(&bytes, prefix);
        let mut entries = Vec::new();
        while let Some(entry) = linear.next_entry().unwrap() {
            entries.push(entry);
        }
        for count in 0..=landmarks.len() {
            for target in 1_u16..=99 {
                let key = target.to_be_bytes();
                let mut cursor =
                    BlockCursor::at_key(&bytes, prefix, &landmarks[..count], &key).unwrap();
                assert_eq!(
                    cursor.clone().find(&key).unwrap(),
                    entries.iter().copied().find(|entry| entry.0 == key),
                );
                let expected = entries.iter().copied().filter(|entry| entry.0 >= &key[..]);
                let actual = std::iter::from_fn(|| cursor.next_entry().unwrap())
                    .skip_while(|entry| entry.0 < &key[..]);
                assert!(actual.eq(expected), "target {target}, {count} landmarks");
            }
        }

        // Bypass block authentication in this decoder test to exercise the
        // inline CRC check on an exact landmark returned by the seek.
        let value_start = usize::from(landmarks[0]) + 2 + checkpoint::ENTRY_FIXED_BYTES as usize;
        bytes[value_start] ^= 1;
        let key = (2 * (LANDMARK_INTERVAL as u16 + 1)).to_be_bytes();
        let mut cursor = BlockCursor::at_key(&bytes, prefix, &landmarks, &key).unwrap();
        for hints in [&landmarks[..], &[]] {
            let probe = BlockCursor::at_key(&bytes, prefix, hints, &key).unwrap();
            assert_eq!(
                probe.find(&key).unwrap_err().to_string(),
                "checkpoint inline value checksum mismatch"
            );
        }
        let error = cursor.next_entry().unwrap_err();
        assert_eq!(
            error.to_string(),
            "checkpoint inline value checksum mismatch"
        );
    }

    #[test]
    fn snapshots_share_the_verified_file_and_directory_until_the_last_drop() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join("store");
        let checkpoint = root.path().join("index");
        let store = crate::Store::open(&path).unwrap();
        store.put(b"key", b"original").unwrap();
        let digest = store.checkpoint_to(&checkpoint).unwrap();
        drop(store);
        let base =
            crate::test_support::retry_lock(|| CheckpointView::open(&path, &checkpoint, &digest))
                .unwrap();
        let first = base.for_snapshot();
        let second = base.for_snapshot();
        assert!(Arc::ptr_eq(&first.index, &base.index));
        assert!(Arc::ptr_eq(&second.index, &base.index));
        assert!(first._lock_file.is_none() && second._lock_file.is_none());
        let index = Arc::downgrade(&base.index);
        std::fs::remove_file(&checkpoint).unwrap();
        assert_eq!(
            first.get(b"key").unwrap().as_deref(),
            Some(&b"original"[..])
        );
        drop(first);
        drop(second);
        assert!(index.upgrade().is_some());
        drop(base);
        assert!(index.upgrade().is_none());
    }

    #[test]
    fn prefix_order_is_exact_or_requires_full_key_comparison() {
        let mut keys = Vec::new();
        for len in (1..=40).chain(250..=270) {
            for fill in [0_u8, 42, 255] {
                let key = vec![fill; len];
                keys.push(key.clone());
                for position in [0, len / 2, len - 1] {
                    let mut different = key.clone();
                    different[position] = fill.wrapping_add(1);
                    keys.push(different);
                }
            }
        }
        for first in &keys {
            let prefix = &first[..first.len().min(MAX_FIRST_KEY_PREFIX_BYTES)];
            for key in &keys {
                match compare_key_prefix(prefix, first.len(), key) {
                    Some(ordering) => assert_eq!(ordering, first.cmp(key)),
                    None => {
                        assert!(
                            first.len() > MAX_FIRST_KEY_PREFIX_BYTES
                                && key.len() > MAX_FIRST_KEY_PREFIX_BYTES
                        );
                        assert_eq!(
                            &first[..MAX_FIRST_KEY_PREFIX_BYTES],
                            &key[..MAX_FIRST_KEY_PREFIX_BYTES]
                        );
                    }
                }
            }
        }
    }

    #[test]
    fn shared_prefix_keys_over_16_bytes_avoid_intermediate_block_reads() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join("store");
        let checkpoint = root.path().join("index");
        // Document-style 32-byte shared prefix across many blocks.
        let shared = b"\0emda-document\x01D\0\x05items-collection";
        let keys = (0_u32..3_000)
            .map(|n| {
                let mut key = shared.to_vec();
                key.extend_from_slice(format!("{n:08}").as_bytes());
                key
            })
            .collect::<Vec<_>>();
        let store = crate::Store::open(&path).unwrap();
        for chunk in keys.chunks(500) {
            let ops = chunk
                .iter()
                .map(|key| crate::BatchOperation::Put { key, value: b"ok" })
                .collect::<Vec<_>>();
            store.write_batch(&ops).unwrap();
        }
        let digest = store.checkpoint_to(&checkpoint).unwrap();
        store.close_private_store().unwrap();

        let view = CheckpointView::open(&path, &checkpoint, &digest).unwrap();
        assert!(view.block_count() >= 4, "need multi-block checkpoint");
        // Limit=1 counts misses without storing blocks in the cache.
        view.set_block_cache_limit(1).unwrap();
        assert_eq!(view.get(&keys[1_500]).unwrap().as_deref(), Some(&b"ok"[..]));
        let status = view.block_cache_status().unwrap();
        assert_eq!(
            status.misses, 1,
            "32-byte shared prefix must resolve target block with zero intermediate reads: {status:?}"
        );
    }

    #[test]
    fn shared_prefix_keys_over_256_bytes_fall_back_to_verified_blocks_accurately() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join("store");
        let checkpoint = root.path().join("index");
        let shared = vec![b'p'; MAX_FIRST_KEY_PREFIX_BYTES + 44];
        let keys = (0_u32..260)
            .map(|n| {
                let mut key = shared.clone();
                key.extend_from_slice(format!("-{n:05}").as_bytes());
                key
            })
            .collect::<Vec<_>>();
        let store = crate::Store::open(&path).unwrap();
        let ops = keys
            .iter()
            .map(|key| crate::BatchOperation::Put { key, value: b"v" })
            .collect::<Vec<_>>();
        store.write_batch(&ops).unwrap();
        let digest = store.checkpoint_to(&checkpoint).unwrap();
        store.close_private_store().unwrap();

        let view = CheckpointView::open(&path, &checkpoint, &digest).unwrap();
        assert!(view.block_count() >= 3);
        let middle = view.block_count() / 2;
        let mut bytes = Vec::new();
        view.read_block(&view.index.file, &view.index.blocks[middle], &mut bytes)
            .unwrap();
        let (first, _) = BlockCursor::new(&bytes, view.prefix)
            .next()
            .unwrap()
            .unwrap();
        // Count block reads without retaining them across lookups.
        view.set_block_cache_limit(1).unwrap();
        assert_eq!(view.get(first).unwrap().as_deref(), Some(&b"v"[..]));
        assert_eq!(view.block_cache_status().unwrap().misses, 1);
        for key in &keys {
            assert_eq!(view.get(key).unwrap().as_deref(), Some(&b"v"[..]));
        }
        let mut missing_mid = shared.clone();
        missing_mid.extend_from_slice(b"-00120x");
        assert_eq!(view.get(&missing_mid).unwrap(), None);
        let scanned = view.scan(Some(&keys[10]), Some(&keys[200]), 300).unwrap();
        assert_eq!(
            scanned.into_iter().map(|(k, _)| k).collect::<Vec<_>>(),
            keys[11..200]
        );
    }
}
