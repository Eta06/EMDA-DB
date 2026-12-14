//! Experimental delta-run publication, merging and delta-aware opening.
//!
//! Only a store opened with [`CheckpointStore::open_managed_with_deltas`]
//! publishes, merges or reads delta runs. Every other open path refuses a
//! manifest that lists them.
//!
//! Runs are disk-block files (`EMDADLT2`). Opening a store verifies every run
//! against the log: the whole prefix is hashed once, and each run's range is
//! replayed into a map of at most `max_tail_keys` keys and compared with the
//! run entry by entry. Publication and merging only produce runs that fit
//! that bound, so a published store can always be reopened this way.
//!
//! Verification differs from a full rollover in one documented way. A delta
//! publication replays and hashes only its own log range, continuing a
//! prefix hash held in memory, so it does not reread older log bytes. A
//! physical change to the already covered prefix after this handle verified
//! it is therefore not detected when the delta is published; the next open
//! hashes the whole log prefix again and refuses the store. A full rollover
//! rereads the prefix and detects it at publication time. A merge reads its
//! input runs, verifying each block, and does not reread the log.
use super::delta_blocks::{self, BlockRun, RunEntry, RunHeader, Written};
use super::delta_quota::{LiveSize, ReserveUse};
use super::selection::{self, DeltaChain, DeltaRef};
use super::{CheckpointStore, State, StateWrite};
use crate::log::{Log, ValueLocation};
use crate::record;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::io;
use std::sync::Arc;

/// Most delta runs a chain holds; maintenance merges make room.
pub(crate) const MAX_PROTOTYPE_RUNS: usize = MAX_CHAIN_RUNS;
/// Most delta runs a chain holds.
pub(crate) const MAX_CHAIN_RUNS: usize = 10;
/// Highest level a merge produces until runs can be folded into the base.
pub(crate) const MAX_LEVEL: u32 = 2;
/// Runs from which an adjacent same-level pair may be merged early.
pub(crate) const FALLBACK_RUNS: usize = 8;

/// Chooses the runs one maintenance merge replaces, given each run's level
/// oldest first: the oldest three adjacent runs of one level below
/// `MAX_LEVEL`, or, once the chain reaches `FALLBACK_RUNS`, the oldest
/// adjacent same-level pair below `MAX_LEVEL`. Runs of different levels are
/// never merged together, and no selection skips a run. `None` means no
/// eligible merge; a full chain then refuses further runs.
pub(crate) fn select_merge(levels: &[u32]) -> Option<std::ops::Range<usize>> {
    let mut start = 0;
    while start < levels.len() {
        let mut end = start;
        while end < levels.len() && levels[end] == levels[start] {
            end += 1;
        }
        if levels[start] < MAX_LEVEL && end - start >= 3 {
            return Some(start..start + 3);
        }
        start = end;
    }
    if levels.len() >= FALLBACK_RUNS {
        return (0..levels.len().saturating_sub(1))
            .find(|&i| levels[i] == levels[i + 1] && levels[i] < MAX_LEVEL)
            .map(|i| i..i + 2);
    }
    None
}
/// Largest directory of one overlay-sized run held in memory.
pub(crate) const MAX_RUN_DIRECTORY_BYTES: u64 = 1024 * 1024;

/// Explicit bounds for a merged run larger than the overlay. Opening verifies
/// such a run against the log through bounded spill files, never one map.
#[derive(Clone, Copy, Debug)]
pub(super) struct LargeRunLimits {
    /// Entries in one run, including tombstones.
    pub(super) max_entries: u64,
    /// Encoded bytes of one run file.
    pub(super) max_file_bytes: u64,
    /// Bytes of its block directory held in memory while it is open.
    pub(super) max_directory_bytes: u64,
    /// Distinct keys and key bytes held in memory per spill chunk.
    pub(super) chunk_keys: usize,
    pub(super) chunk_key_bytes: usize,
    /// Scratch bytes written and read by the spill files of one verification.
    pub(super) max_scratch_bytes: u64,
    pub(super) max_scratch_read_bytes: u64,
    /// Spill files merged at once.
    pub(super) fan_in: usize,
    /// Log operations replayed for one run's range.
    pub(super) max_replay_operations: u64,
}

pub(super) const LARGE_RUN_LIMITS: LargeRunLimits = LargeRunLimits {
    max_entries: 4 * 1024 * 1024,
    max_file_bytes: 512 * 1024 * 1024,
    max_directory_bytes: 16 * 1024 * 1024,
    chunk_keys: 16_384,
    chunk_key_bytes: 4 * 1024 * 1024,
    max_scratch_bytes: 1024 * 1024 * 1024,
    max_scratch_read_bytes: 8 * 1024 * 1024 * 1024,
    fan_in: 16,
    max_replay_operations: 32 * 1024 * 1024,
};

type Changes = BTreeMap<Arc<[u8]>, Option<ValueLocation>>;

mod overlap;

/// Phase durations of one delta-mode open, for diagnosis.
#[derive(Clone, Copy, Debug, Default)]
pub(super) struct OpenTimings {
    pub(super) total: std::time::Duration,
    /// Replay of the log after the newest run into the overlay.
    pub(super) suffix_replay: std::time::Duration,
    /// Base checkpoint and whole log prefix verification.
    pub(super) prefix_verify: std::time::Duration,
    /// Every run: open, replay of its range, map or spill comparison.
    pub(super) runs_verify: std::time::Duration,
    /// Binding and synchronizing an unwitnessed complete tail.
    pub(super) adoption: std::time::Duration,
}

/// A running SHA-256 of the log prefix `[0, boundary]` for one log file.
pub(super) struct PrefixHash {
    pub(super) log_id: Option<crate::witness::LogId>,
    pub(super) boundary: u64,
    pub(super) hasher: Sha256,
}

/// Bounds for one run, derived from the overlay limits: every run, merged or
/// not, holds at most `max_keys` keys, so opening can verify it against the
/// log within the same memory as the overlay.
#[derive(Clone, Copy, Debug)]
pub(super) struct DeltaLimits {
    pub(super) max_keys: usize,
    pub(super) max_file_bytes: u64,
    pub(super) large: LargeRunLimits,
}

impl DeltaLimits {
    pub(super) fn new(max_keys: usize, max_key_bytes: usize) -> Self {
        // Header, trailer, every entry, and a directory entry per entry.
        let entry = 2 + 16 + 4 + 4 + 8 + 32;
        let max_file_bytes = (delta_blocks::HEADER_BYTES as u64 + 40)
            .saturating_add(max_keys as u64 * entry)
            .saturating_add(2 * max_key_bytes as u64);
        Self {
            max_keys,
            max_file_bytes,
            large: LARGE_RUN_LIMITS,
        }
    }

    /// Whether a run of `entries` keys is verified through the overlay-sized
    /// map rather than spill files.
    fn small(self, entries: u64) -> bool {
        entries <= self.max_keys as u64
    }

    fn max_entries(self) -> u64 {
        self.large.max_entries.max(self.max_keys as u64)
    }

    fn open_limits(self, entries: u64) -> delta_blocks::OpenLimits {
        if self.small(entries) {
            delta_blocks::OpenLimits {
                max_file_bytes: self.max_file_bytes,
                max_directory_bytes: MAX_RUN_DIRECTORY_BYTES,
                max_blocks: self.max_keys as u64,
            }
        } else {
            delta_blocks::OpenLimits {
                max_file_bytes: self.large.max_file_bytes,
                max_directory_bytes: self.large.max_directory_bytes,
                max_blocks: self.large.max_entries,
            }
        }
    }

    // Directory bytes a writer may produce for a run within these limits.
    fn max_directory_bytes(self) -> u64 {
        self.large.max_directory_bytes.max(MAX_RUN_DIRECTORY_BYTES)
    }
}

fn unsupported(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::Unsupported, message)
}

/// Checks a manifest's chain against the run bounds and the base, before
/// any run file is opened.
pub(super) fn admit_chain(
    chain: &DeltaChain,
    base_boundary: u64,
    limits: DeltaLimits,
) -> io::Result<()> {
    if chain.runs.len() > MAX_PROTOTYPE_RUNS {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "delta chain has too many runs",
        ));
    }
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
        let fits = if limits.small(run.entries) {
            run.file_bytes <= limits.max_file_bytes
        } else {
            run.entries <= limits.large.max_entries && run.file_bytes <= limits.large.max_file_bytes
        };
        if !fits {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "delta run exceeds the bound its verification needs",
            ));
        }
    }
    Ok(())
}

/// Replays `(start, end]`, hashing it into `hasher`, and returns the final
/// change for every key. More than `max_keys` distinct keys is an error.
fn replay_changes(
    log: &Log,
    start: u64,
    end: u64,
    hasher: &mut Sha256,
    max_keys: usize,
) -> io::Result<Changes> {
    let mut changes = Changes::new();
    // `end` must be a record end within the range: a commit boundary.
    log.visit_records_with_digest(start, end, end, hasher, |key, location| {
        if let Some(existing) = changes.get_mut(key.as_ref()) {
            *existing = location;
            return Ok(());
        }
        if changes.len() >= max_keys {
            return Err(record::invalid_data(
                "delta range has more keys than a run may hold",
            ));
        }
        changes.insert(Arc::from(key.as_ref()), location);
        Ok(())
    })?;
    Ok(changes)
}

// During publication the sorted overlay is already resident. Borrow it for
// the duration of replay instead of allocating a second tree and key copies.
// Each flag records whether the *last* operation seen for that key agrees.
// An unseen key (including a tombstone) must never count as a match.
fn verify_overlay(
    log: &Log,
    start: u64,
    end: u64,
    hasher: &mut Sha256,
    overlay: &Changes,
    max_keys: usize,
) -> io::Result<()> {
    let mismatch = || record::invalid_data("checkpoint overlay does not match verified suffix");
    if overlay.len() > max_keys {
        return Err(record::invalid_data(
            "delta range has more keys than a run may hold",
        ));
    }
    // A zero-padded leading word preserves order. Equal words (including
    // short keys with trailing zeros) always compare the full key.
    fn prefix(key: &[u8]) -> u32 {
        let mut word = [0; 4];
        let len = key.len().min(4);
        word[..len].copy_from_slice(&key[..len]);
        u32::from_be_bytes(word)
    }
    let mut slots: Vec<_> = overlay
        .iter()
        .map(|(key, expected)| (key, expected, prefix(key), false))
        .collect();
    // Ordered inserts often replay adjacent slots. The hint is only a
    // candidate: compare the entire key and search normally on a miss.
    let mut next = 0;
    log.visit_records_with_digest(start, end, end, hasher, |key, location| {
        let index = if slots
            .get(next)
            .is_some_and(|slot| slot.0.as_ref() == key.as_ref())
        {
            next
        } else {
            let word = prefix(&key);
            slots
                .binary_search_by(|(candidate, _, head, _)| {
                    head.cmp(&word)
                        .then_with(|| candidate.as_ref().cmp(key.as_ref()))
                })
                .map_err(|_| mismatch())?
        };
        next = index + 1;
        let (_, expected, _, matches) = &mut slots[index];
        *matches = **expected == location;
        Ok(())
    })?;
    if slots.iter().all(|slot| slot.3) {
        Ok(())
    } else {
        Err(mismatch())
    }
}

fn check_prefix(hasher: &Sha256, run: &BlockRun) -> io::Result<()> {
    if <[u8; 32]>::from(hasher.clone().finalize()) != run.header.prefix_digest {
        return Err(record::invalid_data(
            "delta run prefix digest does not match the log",
        ));
    }
    Ok(())
}

/// Verifies a run larger than the overlay against the replay of its range
/// without holding that replay in memory. The range is replayed into bounded
/// spill files under a private stage in `scratch`, where every touched key
/// keeps its final change, a delete as a tombstone, and the sorted result is
/// compared with the run entry by entry. Nothing in the store, its log or its
/// manifest is changed, and no tail is adopted. The stage is removed on
/// return, including after an error.
pub(super) fn verify_large_run(
    log: &Log,
    run: &BlockRun,
    hasher: &mut Sha256,
    limits: LargeRunLimits,
    scratch: &std::path::Path,
) -> io::Result<()> {
    let mut spill_limits = super::rebuild_spill::SpillLimits::new(
        limits.chunk_keys,
        limits.chunk_key_bytes,
        limits.max_scratch_bytes,
        limits.fan_in,
        limits.max_replay_operations,
    )?;
    spill_limits.max_spill_read_bytes = Some(limits.max_scratch_read_bytes);
    let mut spill = super::rebuild_spill::SpillSession::create(scratch, spill_limits, 0, 0, 0)?;
    let (parent, boundary) = (run.header.parent, run.header.boundary);
    // A key's state before the range is irrelevant to the run: a delete in
    // the range is a canonical tombstone whether or not the base held the key.
    log.visit_records_with_digest(parent, boundary, boundary, hasher, |key, location| {
        spill.push_final_state(&key, location)
    })?;
    check_prefix(hasher, run)?;
    spill.prepare_for_emit()?;
    let mismatch = || record::invalid_data("delta run does not match the replay of its log range");
    let mut stream = run.stream();
    let mut key = Vec::new();
    while let Some(state) = spill.read_latest(&mut key)? {
        match stream.next().transpose()? {
            Some((run_key, location)) if run_key[..] == key[..] && location == state => {}
            _ => return Err(mismatch()),
        }
    }
    if stream.next().is_some() {
        return Err(mismatch());
    }
    Ok(())
}

fn require_equal(run: &BlockRun, expected: &Changes, message: &'static str) -> io::Result<()> {
    if run.matches_entries(
        expected
            .iter()
            .map(|(key, location)| (key.as_ref(), *location)),
    )? {
        Ok(())
    } else {
        Err(record::invalid_data(message))
    }
}

fn written(reference: &DeltaRef) -> Written {
    Written {
        digest: reference.digest,
        file_bytes: reference.file_bytes,
        entries: reference.entries,
    }
}

/// Opens every run of a verified base's chain, requires each to match its
/// manifest, the log identity, its prefix digest and the exact replay of its
/// range. `hasher` covers `[0, base boundary]` on entry and the newest run's
/// boundary on return.
pub(super) fn verify_chain(
    log: &Log,
    chain: &DeltaChain,
    witnessed: u64,
    hasher: &mut Sha256,
    limits: DeltaLimits,
    scratch: &std::path::Path,
) -> io::Result<Vec<Arc<BlockRun>>> {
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
        let run = BlockRun::open(
            &reference.path,
            written(reference),
            limits.open_limits(reference.entries),
        )?;
        if run.header.log_id != log_id
            || run.header.parent != reference.parent
            || run.header.boundary != reference.boundary
        {
            return Err(record::invalid_data(
                "delta run does not match its manifest",
            ));
        }
        if limits.small(reference.entries) {
            let replayed = replay_changes(
                log,
                reference.parent,
                reference.boundary,
                hasher,
                limits.max_keys,
            )?;
            check_prefix(hasher, &run)?;
            require_equal(
                &run,
                &replayed,
                "delta run does not match the replay of its log range",
            )?;
        } else {
            verify_large_run(log, &run, hasher, limits.large, scratch)?;
        }
        runs.push(Arc::new(run));
    }
    Ok(runs)
}

/// Requires the writer's bytes in `[start, end)` to be the ones replayed
/// when opening, before an unwitnessed complete tail is adopted.
pub(super) fn bind_suffix(log: &Log, start: u64, end: u64, digest: &[u8; 32]) -> io::Result<()> {
    if log.len()? != end || start > end {
        return Err(record::invalid_data(
            "checkpoint log length changed during replay",
        ));
    }
    let mut suffix = Sha256::new();
    let mut bytes = vec![0_u8; 64 * 1024];
    let mut offset = start;
    while offset < end {
        let count = (end - offset).min(bytes.len() as u64) as usize;
        log.read_bytes(&mut bytes[..count], offset)?;
        suffix.update(&bytes[..count]);
        offset += count as u64;
    }
    if suffix.finalize().as_slice() != digest {
        return Err(record::invalid_data(
            "checkpoint log suffix changed during replay",
        ));
    }
    Ok(())
}

/// Injection points for publication tests. `before_manifest` runs before
/// the replacement starts (a failure there is a certain non-publication);
/// `sync_manifest` synchronizes the directory after the rename (a failure
/// there leaves the outcome uncertain).
pub(super) struct Hooks<B, S, C> {
    pub(super) before_manifest: B,
    pub(super) sync_manifest: S,
    pub(super) before_cleanup: C,
}

type NoHooks =
    Hooks<fn() -> io::Result<()>, fn(&std::path::Path) -> io::Result<()>, fn() -> io::Result<()>>;

#[derive(Clone, Copy, PartialEq, Eq)]
enum PublishPhase {
    Replay,
    Readback,
}

fn no_hooks() -> NoHooks {
    Hooks {
        before_manifest: || Ok(()),
        sync_manifest: selection::sync_ancestors,
        before_cleanup: || Ok(()),
    }
}

/// Barriers that let tests run writes between maintenance phases.
pub(super) struct MaintenanceBarriers<'a> {
    pub(super) after_capture: &'a mut dyn FnMut() -> io::Result<()>,
    pub(super) before_publish: &'a mut dyn FnMut() -> io::Result<()>,
}

/// Outcome of one maintenance step.
#[derive(Clone, Debug, PartialEq, Eq)]
#[doc(hidden)]
pub enum MaintenanceOutcome {
    /// No merge is eligible.
    Idle,
    /// `inputs` runs were replaced by one run of `entries` entries.
    Merged { inputs: usize, entries: u64 },
    /// The captured runs changed before publication; nothing was published.
    Stale,
    /// `runs` runs were folded into a new base of `keys` live keys.
    Folded { runs: usize, keys: u64 },
}

// A staged run owned by an in-flight maintenance step, outside the writer
// gate. Orphan cleanup never removes it; dropping the guard removes the
// file unless it was published.
struct StagingClaim<'a> {
    store: &'a CheckpointStore,
    path: std::path::PathBuf,
    published: bool,
}

impl Drop for StagingClaim<'_> {
    fn drop(&mut self) {
        if !self.published {
            let _ = std::fs::remove_file(&self.path);
        }
        if let Ok(mut staging) = self.store.delta_capacity.staging.lock() {
            staging.retain(|path| path != &self.path);
        }
    }
}

/// Leftovers found by an orphan scan.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
#[doc(hidden)]
pub struct DeltaOrphans {
    /// Run files neither selected nor read by a snapshot.
    pub runs: Vec<std::path::PathBuf>,
    /// Abandoned stages from an interrupted open or rebuild.
    pub stages: Vec<std::path::PathBuf>,
    /// Entries with a run suffix whose name or type is not this store's.
    pub skipped: Vec<std::path::PathBuf>,
}

// Exactly `base-<20 digits>-<lowercase hex>.emda-base`, as folding names.
fn is_base_name(name: &str) -> bool {
    name.strip_prefix("base-")
        .and_then(|rest| rest.strip_suffix(".emda-base"))
        .is_some_and(is_boundary_nonce)
}

// Exactly `delta-<20 digits>-<lowercase hex>.emda-run`, as `run_path` names.
fn is_run_name(name: &str) -> bool {
    name.strip_prefix("delta-")
        .and_then(|rest| rest.strip_suffix(".emda-run"))
        .is_some_and(is_boundary_nonce)
}

fn is_boundary_nonce(stem: &str) -> bool {
    let Some((boundary, nonce)) = stem.split_once('-') else {
        return false;
    };
    boundary.len() == 20
        && boundary.bytes().all(|b| b.is_ascii_digit())
        && !nonce.is_empty()
        && nonce.len() <= 32
        && nonce
            .bytes()
            .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

/// Runs from which maintenance folds when no merge is eligible. The
/// experimental `EMDA_PROBE_FOLD_AT` (2 to `FALLBACK_RUNS`) folds earlier,
/// leaving room in the chain while the fold runs.
fn fold_threshold() -> usize {
    static AT: std::sync::OnceLock<usize> = std::sync::OnceLock::new();
    *AT.get_or_init(|| {
        std::env::var("EMDA_PROBE_FOLD_AT")
            .ok()
            .and_then(|value| value.parse().ok())
            .filter(|at| (2..=FALLBACK_RUNS).contains(at))
            .unwrap_or(FALLBACK_RUNS)
    })
}

fn cached_prefix_enabled() -> bool {
    static ENABLED: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    *ENABLED.get_or_init(|| std::env::var_os("EMDA_PROBE_FOLD_CACHED_PREFIX").is_some())
}

fn nonce() -> u128 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |elapsed| elapsed.as_nanos())
}

#[derive(Default)]
struct FoldStats {
    /// Live keys in the folded result.
    count: u64,
    /// Keys in the base.
    base_live: u64,
    /// Keys the runs touch that the base does not hold.
    touched_new: u64,
}

/// Streams the base with `runs` (oldest first) applied: a run's newest
/// change wins and a tombstone removes the key.
pub(super) type BlockRunRef = BlockRun;

/// Visits the live entries of `base` with `runs` applied (an index pass).
pub(super) fn visit_live(
    base: &crate::checkpoint_view::CheckpointView,
    runs: &[&BlockRun],
    mut emit: impl FnMut(&[u8], ValueLocation) -> io::Result<()>,
) -> io::Result<u64> {
    if runs.is_empty() {
        let mut count = 0;
        base.visit_verified_blocks(|key, location, _| {
            count += 1;
            emit(key, location)
        })?;
        return Ok(count);
    }
    fold_entries(base, runs, |key, location, _| emit(key, location)).map(|stats| stats.count)
}

fn fold_entries(
    base: &crate::checkpoint_view::CheckpointView,
    runs: &[&BlockRun],
    mut emit: impl FnMut(&[u8], ValueLocation, Option<&[u8]>) -> io::Result<()>,
) -> io::Result<FoldStats> {
    let mut changes = delta_blocks::merge(runs)?.peekable();
    let mut stats = FoldStats::default();
    base.visit_verified_blocks(|key, location, inline| {
        stats.base_live += 1;
        loop {
            match changes.peek() {
                Some(Ok((next, _))) if next[..] < *key => {
                    let (next, change) = changes.next().expect("peeked")?;
                    stats.touched_new += 1;
                    if let Some(change) = change {
                        emit(&next, change, None)?;
                        stats.count += 1;
                    }
                }
                Some(Err(_)) => return Err(changes.next().expect("peeked").unwrap_err()),
                _ => break,
            }
        }
        // A run's newer version replaces the base entry and its inline value.
        let (chosen, inline) = if matches!(changes.peek(), Some(Ok((next, _))) if next[..] == *key)
        {
            (changes.next().expect("peeked")?.1, None)
        } else {
            (Some(location), inline)
        };
        if let Some(chosen) = chosen {
            emit(key, chosen, inline)?;
            stats.count += 1;
        }
        Ok(())
    })?;
    for change in changes {
        let (key, change) = change?;
        stats.touched_new += 1;
        if let Some(change) = change {
            emit(&key, change, None)?;
            stats.count += 1;
        }
    }
    Ok(stats)
}

fn run_path(store: &std::path::Path, boundary: u64) -> std::path::PathBuf {
    // A unique name: a run left by an uncertain earlier attempt is never
    // reused or removed.
    let nonce = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |elapsed| elapsed.as_nanos());
    store.join(format!("delta-{boundary:020}-{nonce:x}.emda-run"))
}

impl CheckpointStore {
    /// Experimental: opens a managed store and its delta runs, verifying the
    /// whole log prefix once and every run against the replay of its range.
    /// Rollovers on this handle publish delta runs instead of a new base.
    /// A run that fails verification fails the open; it never falls back to
    /// the base alone. An unwitnessed complete tail is not adopted here.
    #[doc(hidden)]
    pub fn open_managed_with_deltas(path: impl AsRef<std::path::Path>) -> io::Result<Self> {
        Self::open_delta_reader(path.as_ref(), false)
    }

    /// Use page-sized point-read groups on eligible bases. The request
    /// follows folds and reclaim but must be reapplied on a fresh open.
    /// Does not enable inline writes or change the verified cache limit.
    #[doc(hidden)]
    pub fn open_managed_with_delta_point_reads(
        path: impl AsRef<std::path::Path>,
    ) -> io::Result<Self> {
        Self::open_delta_reader(path.as_ref(), true)
    }

    pub(super) fn open_delta_reader(path: &std::path::Path, point_reads: bool) -> io::Result<Self> {
        Self::open_source_using(
            path,
            super::OpenSource::ManagedWithDeltas,
            super::OpenLimits::default(),
            super::RecoveryOptions {
                point_reads,
                ..(super::CheckpointRecoveryLimits::default(), None).into()
            },
            crate::log::Log::open_checkpoint_writer,
            selection::synchronize,
            None,
        )
    }

    pub(super) fn delta_limits(&self) -> DeltaLimits {
        DeltaLimits::new(self.max_tail_keys, self.max_tail_key_bytes)
    }

    /// Experimental: publishes the overlay as a delta run. The caller holds
    /// the writer gate. See the module notes for the verification model.
    pub(super) fn publish_delta_locked(&self, state: &mut StateWrite<'_>) -> io::Result<()> {
        let result = self.fence_uncertain(state, |store, state| {
            store.publish_delta_inner(state, None, no_hooks(), |_| {})
        });
        if result.is_ok() {
            // A new run may make a merge or fold eligible.
            self.delta_capacity.request();
        }
        result
    }

    // A failed or uncertain manifest replacement poisons the handle;
    // reopening resolves the visible manifest.
    fn fence_uncertain(
        &self,
        state: &mut StateWrite<'_>,
        action: impl FnOnce(&Self, &mut StateWrite<'_>) -> io::Result<()>,
    ) -> io::Result<()> {
        if !self.delta_mode {
            return Err(unsupported("delta runs need open_managed_with_deltas"));
        }
        let result = action(self, state);
        if let Err(error) = &result {
            if error.kind() == io::ErrorKind::Other {
                state.failed = true;
            }
        }
        result
    }

    fn publication_bound(state: &StateWrite<'_>) -> u64 {
        // The run's largest size: every entry, and a directory entry per
        // block of at least `TARGET_BLOCK` bytes (one more for the last).
        let data: u64 = state
            .view
            .overlay
            .keys()
            .map(|key| 2 + key.len() as u64 + 16)
            .sum();
        let blocks = data / delta_blocks::TARGET_BLOCK as u64 + 1;
        delta_blocks::HEADER_BYTES as u64 + 40 + data + blocks * (2 + 1024 + 48)
    }

    fn publish_delta_inner(
        &self,
        state: &mut StateWrite<'_>,
        prepared: Option<overlap::Prepared>,
        hooks: Hooks<
            impl FnOnce() -> io::Result<()>,
            impl FnOnce(&std::path::Path) -> io::Result<()>,
            impl FnOnce() -> io::Result<()>,
        >,
        mut observe: impl FnMut(PublishPhase),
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
        if references.len() >= MAX_CHAIN_RUNS {
            self.delta_capacity.request();
            return Err(super::delta_worker::chain_full());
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
        // Admit the run against the quota (and reclaim reserve) before the
        // prefix hash and suffix replay: a refusal must stay cheap, and the
        // cached prefix hash must not be consumed by a refused attempt.
        let bound = Self::publication_bound(state);
        if prepared.is_some() {
            self.admit_maintenance(1, bound)?;
        }
        let fold_files = self.fold_files_of(state);
        let _quota = self.reserve_delta_quota(bound, (ReserveUse::Run, fold_files))?;
        self.log.verify_witness()?;
        // The writer gate still excludes appends and selection changes.
        // Readers (including new snapshots) may pin this committed overlay
        // throughout replay. Reacquire exclusive state before staging files.
        // Leave the verified state intact if replay or staging fails.
        let cached = state
            .prefix_hash
            .as_ref()
            .filter(|p| p.boundary == start && p.log_id == Some(log_id))
            .map(|p| p.hasher.clone());
        let expected = state.view.deltas.last().map_or_else(
            || state.view.base.log_digest(),
            |run| run.header.prefix_digest,
        );

        let overlay = Arc::clone(&state.view.overlay);
        let limits = self.delta_limits();
        let replay = state
            .state
            .unlocked(|| {
                observe(PublishPhase::Replay);
                if let Some(prepared) = prepared {
                    return prepared.finish(&self.log, boundary, &overlay, limits.max_keys);
                }
                let mut hasher = match cached {
                    Some(hash) => hash,
                    None => {
                        // A cold cache (e.g. after adoption) must not let a
                        // changed base become the next run's trusted prefix.
                        let hash = crate::checkpoint::hash_log_prefix(&self.log, start)?;
                        if <[u8; 32]>::from(hash.clone().finalize()) != expected {
                            return Err(record::invalid_data("delta parent log prefix mismatch"));
                        }
                        hash
                    }
                };
                verify_overlay(
                    &self.log,
                    start,
                    boundary,
                    &mut hasher,
                    &overlay,
                    limits.max_keys,
                )?;
                Ok::<_, io::Error>(hasher)
            })
            .map_err(|_| super::uncertain())?;
        self.ensure_healthy(state)?;
        let hasher = replay?;
        let header = RunHeader {
            level: 0,
            log_id,
            parent: start,
            boundary,
            prefix_digest: hasher.clone().finalize().into(),
        };
        let path = run_path(&self.path, boundary);
        // Orphan cleanup also takes the writer gate. No reader can see
        // the new file through the selection until publication below.
        let staged = state.state.unlocked(|| {
            self.stage_run(
                &path,
                header,
                limits,
                overlay.iter().map(|(k, v)| Ok((k.as_ref(), *v))),
                |run| {
                    observe(PublishPhase::Readback);
                    require_equal(run, &overlay, "staged delta run does not read back")
                },
            )
        });
        // On poison, remove only a file we successfully created. stage_run
        // handles partial files and never unlinks a pre-existing path.
        if staged.is_err() || self.ensure_healthy(state).is_err() {
            if staged
                .unwrap_or_else(std::sync::PoisonError::into_inner)
                .is_ok()
            {
                let _ = std::fs::remove_file(&path);
            }
            return Err(super::uncertain());
        }
        let run = staged.expect("checked for poison")?;
        references.push(DeltaRef {
            path: path.clone(),
            digest: run.1.digest,
            parent: start,
            boundary,
            entries: run.1.entries,
            file_bytes: run.1.file_bytes,
        });
        let chain = DeltaChain {
            log_id,
            runs: references,
        };
        self.publish_manifest(
            state,
            &selected,
            chain,
            &path,
            hooks.before_manifest,
            hooks.sync_manifest,
        )?;
        Arc::make_mut(&mut state.view.deltas).push(Arc::new(run.0));
        state.view.overlay = Arc::new(Default::default());
        self.reset_overlay_tombstones();
        state.view.tail_bytes = 0;
        state.view.tail_operations = 0;
        state.overlay_key_bytes = 0;
        state.prefix_hash = Some(Box::new(PrefixHash {
            log_id: Some(log_id),
            boundary,
            hasher,
        }));
        let _ = hooks.before_cleanup;
        Ok(())
    }

    // Writes a new run, synchronizes it and its directory, reopens it against
    // what was written and runs `check`. Before the manifest changes, a
    // failure leaves nothing referenced and removes only this file.
    fn stage_run<K: AsRef<[u8]>>(
        &self,
        path: &std::path::Path,
        header: RunHeader,
        limits: DeltaLimits,
        entries: impl IntoIterator<Item = io::Result<RunEntry<K>>>,
        check: impl FnOnce(&BlockRun) -> io::Result<()>,
    ) -> io::Result<(BlockRun, Written)> {
        let max_keys = limits.max_entries();
        let mut count = 0_u64;
        let bounded = entries.into_iter().map(|entry| {
            count += 1;
            if count > max_keys {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidInput,
                    "delta run would exceed the bound its verification needs",
                ));
            }
            entry
        });
        let written = delta_blocks::write_new(path, header, limits.max_directory_bytes(), bounded)?;
        let staged: io::Result<BlockRun> = (|| {
            crate::directory::sync_existing(&self.path)?;
            // The same limits a reopen admits: a published run can be reopened.
            let run = BlockRun::open(path, written, limits.open_limits(written.entries))?;
            check(&run)?;
            Ok(run)
        })();
        match staged {
            Ok(run) => Ok((run, written)),
            Err(error) => {
                let _ = std::fs::remove_file(path);
                Err(io::Error::new(
                    if error.kind() == io::ErrorKind::Other {
                        io::ErrorKind::InvalidData
                    } else {
                        error.kind()
                    },
                    error,
                ))
            }
        }
    }

    // Replaces the manifest. From the replacement on an error is uncertain:
    // every file is kept and the error kind is `Other`, which fences.
    // Replaces the manifest with `selected` plus `chain`.
    fn publish_manifest(
        &self,
        state: &mut State,
        selected: &selection::Selection,
        chain: DeltaChain,
        new_file: &std::path::Path,
        before_manifest: impl FnOnce() -> io::Result<()>,
        sync_manifest: impl FnOnce(&std::path::Path) -> io::Result<()>,
    ) -> io::Result<()> {
        let next = admit_chain(&chain, state.view.base.log_boundary(), self.delta_limits())
            .and_then(|()| selected.with_deltas(Some(chain)));
        match next {
            Ok(next) => {
                self.publish_selection(state, next, new_file, before_manifest, sync_manifest)
            }
            Err(error) => {
                let _ = std::fs::remove_file(new_file);
                Err(error)
            }
        }
    }

    // Replaces the manifest. A failure before the replacement starts is a
    // certain non-publication: `new_file` is removed and the handle stays
    // healthy. From the replacement on an error is uncertain: every file is
    // kept and the error kind is `Other`, which fences.
    fn publish_selection(
        &self,
        state: &mut State,
        next: selection::Selection,
        new_file: &std::path::Path,
        before_manifest: impl FnOnce() -> io::Result<()>,
        sync_manifest: impl FnOnce(&std::path::Path) -> io::Result<()>,
    ) -> io::Result<()> {
        let tracker = crate::publication_outcome::Tracker::default();
        let result =
            selection::publish_tracked(&self.path, &next, before_manifest, sync_manifest, &tracker);
        match result {
            Ok(()) => {
                state.selection = Some(next);
                Ok(())
            }
            Err(error) if tracker.started() => Err(io::Error::other(format!(
                "delta manifest publication is uncertain: {error}"
            ))),
            Err(error) => {
                let _ = std::fs::remove_file(new_file);
                let kind = match error.kind() {
                    io::ErrorKind::Other => io::ErrorKind::InvalidData,
                    kind => kind,
                };
                Err(io::Error::new(
                    kind,
                    format!("delta manifest was not published: {error}"),
                ))
            }
        }
    }

    /// Experimental: publishes the current overlay as a delta run now.
    #[doc(hidden)]
    pub fn publish_delta(&self) -> io::Result<()> {
        self.with_delta_capacity(|| {
            let mut state = self.write()?;
            self.publish_delta_locked(&mut state)
        })
    }

    /// Experimental: merges every delta run into one, under the writer gate.
    /// The merged run must stay within the bound a reopen can verify against
    /// the log; otherwise nothing is published. Replaced run files are
    /// removed only after the new manifest is durable and no snapshot or
    /// reader still holds them; files that are still held stay on disk.
    #[doc(hidden)]
    pub fn merge_deltas(&self) -> io::Result<()> {
        let mut state = self.write()?;
        self.fence_uncertain(&mut state, |store, state| {
            store.merge_deltas_inner(state, no_hooks())
        })
    }

    pub(super) fn merge_deltas_inner(
        &self,
        state: &mut State,
        hooks: Hooks<
            impl FnOnce() -> io::Result<()>,
            impl FnOnce(&std::path::Path) -> io::Result<()>,
            impl FnOnce() -> io::Result<()>,
        >,
    ) -> io::Result<()> {
        let selected = state
            .selection
            .clone()
            .ok_or_else(|| unsupported("delta runs need a managed selection"))?;
        let chain = selected
            .deltas
            .clone()
            .filter(|chain| chain.runs.len() >= 2)
            .ok_or_else(|| {
                io::Error::new(io::ErrorKind::InvalidInput, "fewer than two runs to merge")
            })?;
        let inputs: Vec<Arc<BlockRun>> = state.view.deltas.as_ref().clone();
        let refs: Vec<&BlockRun> = inputs.iter().map(Arc::as_ref).collect();
        let first = &chain.runs[0];
        let last = chain.runs.last().expect("two runs");
        let header = RunHeader {
            level: (refs.iter().map(|run| run.header.level).max().unwrap_or(0) + 1).min(MAX_LEVEL),
            log_id: chain.log_id,
            parent: first.parent,
            boundary: last.boundary,
            prefix_digest: refs.last().expect("two runs").header.prefix_digest,
        };
        let limits = self.delta_limits();
        let path = run_path(&self.path, last.boundary);
        let merged = self.stage_run(&path, header, limits, delta_blocks::merge(&refs)?, |run| {
            // Compare with a second, independent merge of the inputs.
            let mut again = delta_blocks::merge(&refs)?;
            for entry in run.stream() {
                if Some(entry?) != again.next().transpose()? {
                    return Err(record::invalid_data("merged delta run does not read back"));
                }
            }
            if again.next().is_some() {
                return Err(record::invalid_data("merged delta run does not read back"));
            }
            Ok(())
        })?;
        let next_chain = DeltaChain {
            log_id: chain.log_id,
            runs: vec![DeltaRef {
                path: path.clone(),
                digest: merged.1.digest,
                parent: first.parent,
                boundary: last.boundary,
                entries: merged.1.entries,
                file_bytes: merged.1.file_bytes,
            }],
        };
        self.publish_manifest(
            state,
            &selected,
            next_chain,
            &path,
            hooks.before_manifest,
            hooks.sync_manifest,
        )?;
        state.view.deltas = Arc::new(vec![Arc::new(merged.0)]);
        drop(refs);
        // The manifest is durable. Remove a replaced file only when this
        // handle held the last reference to it.
        (hooks.before_cleanup)()
            .map_err(|error| io::Error::new(io::ErrorKind::InvalidData, error))?;
        for (run, reference) in inputs.into_iter().zip(&chain.runs) {
            if Arc::strong_count(&run) == 1 {
                drop(run);
                std::fs::remove_file(&reference.path)?;
            } else {
                state
                    .retired_runs
                    .push((reference.path.clone(), Arc::downgrade(&run)));
            }
        }
        Ok(())
    }

    /// Experimental: one maintenance step. Under the writer gate it chooses
    /// adjacent runs with [`select_merge`] and captures them with the base,
    /// log and manifest identity. It then writes, synchronizes and verifies
    /// the merged run without the gate, so writes and new runs continue.
    /// Retaking the gate briefly, it publishes only if the base, log and
    /// on-disk manifest are unchanged and the captured runs are still the
    /// same adjacent part of the chain; newer runs and the overlay are kept.
    /// Otherwise it reports `Stale` and removes its staged file.
    #[doc(hidden)]
    pub fn run_delta_maintenance(&self) -> io::Result<MaintenanceOutcome> {
        self.run_delta_maintenance_with(
            MaintenanceBarriers {
                after_capture: &mut || Ok(()),
                before_publish: &mut || Ok(()),
            },
            no_hooks(),
        )
    }

    pub(super) fn run_delta_maintenance_with(
        &self,
        barriers: MaintenanceBarriers<'_>,
        hooks: Hooks<
            impl FnOnce() -> io::Result<()>,
            impl FnOnce(&std::path::Path) -> io::Result<()>,
            impl FnOnce() -> io::Result<()>,
        >,
    ) -> io::Result<MaintenanceOutcome> {
        let limits = self.delta_limits();
        // Capture under the writer gate.
        let (captured, inputs, base, log_generation, claim, header, _quota) = {
            let state = self.write()?;
            if !self.delta_mode {
                return Err(unsupported("delta runs need open_managed_with_deltas"));
            }
            let selected = state
                .selection
                .clone()
                .ok_or_else(|| unsupported("delta runs need a managed selection"))?;
            let chain = match selected.deltas.clone() {
                Some(chain) => chain,
                None => return Ok(MaintenanceOutcome::Idle),
            };
            let levels: Vec<u32> = state
                .view
                .deltas
                .iter()
                .map(|run| run.header.level)
                .collect();
            let Some(range) = select_merge(&levels) else {
                drop(state);
                // No merge is eligible: near the chain limit, fold the runs
                // into the base so the chain can keep growing.
                if levels.len() >= fold_threshold() {
                    return self.fold_into_base_with(barriers, hooks);
                }
                return Ok(MaintenanceOutcome::Idle);
            };
            let inputs: Vec<Arc<BlockRun>> = state.view.deltas[range.clone()].to_vec();
            let entries: u64 = inputs.iter().map(|run| run.entries).sum();
            if entries > limits.max_entries() {
                return Ok(MaintenanceOutcome::Idle);
            }
            // The merged run is at most as large as its inputs.
            let output: u64 = chain.runs[range.clone()]
                .iter()
                .map(|run| run.file_bytes)
                .sum();
            self.admit_maintenance(inputs.len(), output)?;
            let fold_files = self.fold_files_of(&state);
            let quota = self.reserve_delta_quota(output, (ReserveUse::Run, fold_files))?;
            let captured: Vec<DeltaRef> = chain.runs[range].to_vec();
            let first = captured.first().expect("selected runs");
            let last = captured.last().expect("selected runs");
            let header = RunHeader {
                level: inputs.iter().map(|run| run.header.level).max().unwrap_or(0) + 1,
                log_id: chain.log_id,
                parent: first.parent,
                boundary: last.boundary,
                prefix_digest: inputs.last().expect("selected runs").header.prefix_digest,
            };
            let path = run_path(&self.path, last.boundary);
            self.delta_capacity
                .staging
                .lock()
                .map_err(|_| io::Error::other("delta staging registry poisoned"))?
                .push(path.clone());
            let claim = StagingClaim {
                store: self,
                path,
                published: false,
            };
            (
                captured,
                inputs,
                (selected.checkpoint.clone(), selected.digest),
                state.log_generation,
                claim,
                header,
                quota,
            )
        };
        (barriers.after_capture)()?;
        // Stage and verify without the writer gate.
        let refs: Vec<&BlockRun> = inputs.iter().map(Arc::as_ref).collect();
        let (merged, written) = self.stage_run(
            &claim.path,
            header,
            limits,
            delta_blocks::merge(&refs)?,
            |run| {
                let mut again = delta_blocks::merge(&refs)?;
                for entry in run.stream() {
                    if Some(entry?) != again.next().transpose()? {
                        return Err(record::invalid_data("merged delta run does not read back"));
                    }
                }
                if again.next().is_some() {
                    return Err(record::invalid_data("merged delta run does not read back"));
                }
                Ok(())
            },
        )?;
        drop(refs);
        (barriers.before_publish)()?;
        // Publish under the writer gate, only if nothing captured changed.
        let mut state = self.write()?;
        let Some(selected) = state.selection.clone() else {
            return Ok(MaintenanceOutcome::Stale);
        };
        let on_disk = selection::load_with_deltas(&self.path)?;
        let chain = selected.deltas.clone();
        let position = chain.as_ref().and_then(|chain| {
            chain
                .runs
                .windows(captured.len())
                .position(|window| window == captured.as_slice())
        });
        let unchanged = on_disk.as_ref() == Some(&selected)
            && (selected.checkpoint.clone(), selected.digest) == base
            && state.log_generation == log_generation;
        let (Some(chain), Some(position), true) = (chain, position, unchanged) else {
            return Ok(MaintenanceOutcome::Stale);
        };
        let mut runs = chain.runs.clone();
        runs.splice(
            position..position + captured.len(),
            [DeltaRef {
                path: claim.path.clone(),
                digest: written.digest,
                parent: header.parent,
                boundary: header.boundary,
                entries: written.entries,
                file_bytes: written.file_bytes,
            }],
        );
        let next = DeltaChain {
            log_id: chain.log_id,
            runs,
        };
        let mut claim = claim;
        let published = self.publish_manifest(
            &mut state,
            &selected,
            next,
            &claim.path,
            hooks.before_manifest,
            hooks.sync_manifest,
        );
        if let Err(error) = published {
            if error.kind() == io::ErrorKind::Other {
                // Uncertain: keep every file and fence the handle.
                claim.published = true;
                state.failed = true;
            }
            return Err(error);
        }
        claim.published = true;
        let mut deltas = state.view.deltas.as_ref().clone();
        deltas.splice(position..position + captured.len(), [Arc::new(merged)]);
        state.view.deltas = Arc::new(deltas);
        let replaced = inputs.len();
        // The manifest is durable; remove an input only when unheld.
        (hooks.before_cleanup)()
            .map_err(|error| io::Error::new(io::ErrorKind::InvalidData, error))?;
        for (run, reference) in inputs.into_iter().zip(&captured) {
            if Arc::strong_count(&run) == 1 {
                drop(run);
                std::fs::remove_file(&reference.path)?;
            } else {
                state
                    .retired_runs
                    .push((reference.path.clone(), Arc::downgrade(&run)));
            }
        }
        Ok(MaintenanceOutcome::Merged {
            inputs: replaced,
            entries: written.entries,
        })
    }

    /// Experimental: folds every current delta run into a new base
    /// checkpoint at the newest run's boundary. The new base is written,
    /// synchronized and opened under the real checkpoint limits, verifying
    /// the whole log prefix, without the writer gate. It is published only if
    /// the base, log and on-disk manifest are unchanged and the folded runs
    /// are still the oldest part of the chain; newer runs and the overlay are
    /// kept above the new base, and their tombstones still hide base keys.
    /// Deletes in the folded runs remove keys from the new base. Snapshots
    /// taken before keep reading the old base and runs.
    #[doc(hidden)]
    pub fn fold_deltas_into_base(&self) -> io::Result<MaintenanceOutcome> {
        self.fold_into_base_with(
            MaintenanceBarriers {
                after_capture: &mut || Ok(()),
                before_publish: &mut || Ok(()),
            },
            no_hooks(),
        )
    }

    pub(super) fn fold_into_base_with(
        &self,
        barriers: MaintenanceBarriers<'_>,
        hooks: Hooks<
            impl FnOnce() -> io::Result<()>,
            impl FnOnce(&std::path::Path) -> io::Result<()>,
            impl FnOnce() -> io::Result<()>,
        >,
    ) -> io::Result<MaintenanceOutcome> {
        // Capture under the writer gate.
        let (
            (captured, inputs, base_view, base, log_generation, lock, claim, cached_prefix, _quota),
            (growth_at_capture, overlay_at_capture, output_bound),
        ) = {
            let state = self.write()?;
            if !self.delta_mode {
                return Err(unsupported("delta runs need open_managed_with_deltas"));
            }
            let selected = state
                .selection
                .clone()
                .ok_or_else(|| unsupported("delta runs need a managed selection"))?;
            let Some(chain) = selected.deltas.clone() else {
                return Ok(MaintenanceOutcome::Idle);
            };
            let boundary = chain.runs.last().expect("non-empty chain").boundary;
            // The new base is at most the old base plus every folded run.
            let base_bytes = std::fs::metadata(&selected.checkpoint)?.len();
            let runs_bytes: u64 = chain.runs.iter().map(|run| run.file_bytes).sum();
            self.admit_maintenance(chain.runs.len() + 1, base_bytes.saturating_add(runs_bytes))?;
            // The same proven bound limits the writer below.
            let output_bound = self.fold_output_bound(base_bytes.saturating_add(runs_bytes));
            let quota = self.reserve_delta_quota(output_bound, (ReserveUse::Fold, 0))?;
            let path = self
                .path
                .join(format!("base-{boundary:020}-{:x}.emda-base", nonce()));
            self.delta_capacity
                .staging
                .lock()
                .map_err(|_| io::Error::other("delta staging registry poisoned"))?
                .push(path.clone());
            let claim = StagingClaim {
                store: self,
                path,
                published: false,
            };
            // Experimental (`EMDA_PROBE_FOLD_CACHED_PREFIX`): reuse the
            // running prefix hash instead of rereading the prefix, only when
            // it is for this log and exactly the fold boundary. The new base
            // is still opened and verified against the whole log prefix.
            let cached_prefix = cached_prefix_enabled()
                .then(|| state.prefix_hash.as_ref())
                .flatten()
                .filter(|prefix| prefix.boundary == boundary && prefix.log_id == self.log.id())
                .map(|prefix| prefix.hasher.clone());
            (
                (
                    chain.runs.clone(),
                    state.view.deltas.as_ref().clone(),
                    state.view.base.for_snapshot(),
                    (selected.checkpoint.clone(), selected.digest),
                    state.log_generation,
                    state.view.base.share_store_lock()?,
                    claim,
                    cached_prefix,
                    quota,
                ),
                // The reclaim reserve's live bound is carried across the
                // fold: what it writes, the overlay now, growth after now.
                (
                    self.live_growth(),
                    super::delta_quota::overlay_puts(&state.view.overlay),
                    // Only the experimental bound limits the writer; the
                    // ordinary reservation keeps the view limits.
                    (self.fold_may_grow() || output_bound < base_bytes.saturating_add(runs_bytes))
                        .then_some(output_bound),
                ),
            )
        };
        (barriers.after_capture)()?;
        // Build and prove the new base without the writer gate.
        let boundary = captured.last().expect("non-empty chain").boundary;
        let refs: Vec<&BlockRun> = inputs.iter().map(Arc::as_ref).collect();
        let hasher = match cached_prefix {
            Some(hasher) => hasher,
            None => crate::checkpoint::hash_log_prefix(&self.log, boundary)?,
        };
        if <[u8; 32]>::from(hasher.clone().finalize())
            != refs.last().expect("non-empty chain").header.prefix_digest
        {
            return Err(record::invalid_data(
                "folded runs do not match the log prefix",
            ));
        }
        let mut folded_live = LiveSize::default();
        let inline = self.delta_inline_values();
        let stats = fold_entries(&base_view, &refs, |key, location, _| {
            folded_live = folded_live.add(LiveSize::put(key.len(), location.length()));
            Ok(())
        })?;
        let peak = (base_view.historical_peak() as u64)
            .max(stats.base_live + stats.touched_new)
            .try_into()
            .map_err(|_| io::Error::other("checkpoint peak does not fit this platform"))?;
        let digest = crate::checkpoint::create_streaming_tracked_inline(
            &self.log,
            stats.count,
            peak,
            &claim.path,
            |emit| {
                fold_entries(&base_view, &refs, |key, location, value| {
                    emit(key, location, value)
                })
                .map(drop)
            },
            crate::directory::sync_existing,
            crate::checkpoint::StreamingOptions {
                limits: Some(crate::checkpoint_view::CheckpointViewLimits {
                    max_file_bytes: output_bound
                        .map_or(self.checkpoint_view_limits.max_file_bytes, |bound| {
                            self.checkpoint_view_limits.max_file_bytes.min(bound)
                        }),
                    ..self.checkpoint_view_limits
                }),
                tracker: None,
                verified_log: crate::checkpoint::VerifiedLog::prefix_from_replay(boundary, hasher),
                pending_tail: None,
                inline_values: inline,
            },
        )?;
        // Open it as a reopen would, under the same limits.
        // Writers keep appending, so the log only has to still hold the
        // fully hashed prefix.
        let (new_base, verified_hash) = crate::checkpoint_view::CheckpointView::prepare_locked(
            &self.path,
            &claim.path,
            &digest,
            lock,
            self.view_options(),
            (None, None),
            crate::checkpoint_view::TailAdmission::Historical(None),
        )?
        .verify_prefix_of_growing_log()?;
        if new_base.len() != stats.count || new_base.log_boundary() != boundary {
            return Err(record::invalid_data("folded base does not read back"));
        }
        drop(refs);
        (barriers.before_publish)()?;
        // Publish under the writer gate, only if nothing captured changed.
        let mut state = self.write()?;
        let Some(selected) = state.selection.clone() else {
            return Ok(MaintenanceOutcome::Stale);
        };
        let on_disk = selection::load_with_deltas(&self.path)?;
        let chain = selected.deltas.clone();
        let prefix = chain
            .as_ref()
            .is_some_and(|chain| chain.runs.starts_with(&captured));
        let unchanged = on_disk.as_ref() == Some(&selected)
            && (selected.checkpoint.clone(), selected.digest) == base
            && state.log_generation == log_generation;
        let (Some(chain), true, true) = (chain, prefix, unchanged) else {
            return Ok(MaintenanceOutcome::Stale);
        };
        // The base covers a log prefix; check the witness now that writers
        // are excluded.
        self.log.verify_witness()?;
        let rest: Vec<DeltaRef> = chain.runs[captured.len()..].to_vec();
        let next_chain = (!rest.is_empty()).then_some(DeltaChain {
            log_id: chain.log_id,
            runs: rest,
        });
        let next = selection::Selection::new(claim.path.clone(), digest)
            .and_then(|next| next.with_deltas(next_chain.clone()))
            .and_then(|next| {
                if let Some(rest) = &next_chain {
                    admit_chain(rest, boundary, self.delta_limits())?;
                }
                Ok(next)
            })?;
        let mut claim = claim;
        let published = self.publish_selection(
            &mut state,
            next,
            &claim.path,
            hooks.before_manifest,
            hooks.sync_manifest,
        );
        if let Err(error) = published {
            if error.kind() == io::ErrorKind::Other {
                claim.published = true;
                state.failed = true;
            }
            return Err(error);
        }
        claim.published = true;
        let remaining: Vec<Arc<BlockRun>> = state.view.deltas[captured.len()..].to_vec();
        let mut new_base = new_base;
        if let Some(view_log) = Arc::get_mut(&mut new_base.log) {
            view_log.try_share_checkpoint_view_file(&self.log);
        }
        let view = crate::recovered_view::RecoveredCheckpointView {
            base: new_base,
            deltas: Arc::new(remaining),
            overlay: Arc::clone(&state.view.overlay),
            tail_bytes: state.view.tail_bytes,
            tail_operations: state.view.tail_operations,
        };
        // A concurrent publication can extend the chain while the fold
        // verifies its output. Never rewind the cached digest to the base
        // when a newer run still covers part of the prefix.
        let prefix = if view.deltas.is_empty() {
            Some(Box::new(PrefixHash {
                log_id: self.log.id(),
                boundary,
                hasher: verified_hash,
            }))
        } else {
            state
                .prefix_hash
                .take()
                .filter(|p| p.log_id == self.log.id() && p.boundary == view.suffix_start())
        };
        self.install_view(&mut state, view)?;
        state.prefix_hash = prefix;
        self.set_live_bound(
            folded_live
                .add(overlay_at_capture)
                .add(self.live_growth().since(growth_at_capture)),
        );
        let folded = inputs.len();
        // The manifest is durable; remove a folded run only when unheld. The
        // old base stays on disk for snapshots and orphan cleanup.
        (hooks.before_cleanup)()
            .map_err(|error| io::Error::new(io::ErrorKind::InvalidData, error))?;
        drop(base_view);
        for (run, reference) in inputs.into_iter().zip(&captured) {
            if Arc::strong_count(&run) == 1 {
                drop(run);
                std::fs::remove_file(&reference.path)?;
            } else {
                state
                    .retired_runs
                    .push((reference.path.clone(), Arc::downgrade(&run)));
            }
        }
        Ok(MaintenanceOutcome::Folded {
            runs: folded,
            keys: stats.count,
        })
    }

    /// Experimental: phase durations of this handle's delta-mode open, as
    /// (phase, duration) pairs; the remainder of `total` is directory and
    /// configuration work.
    #[doc(hidden)]
    pub fn delta_open_timings(&self) -> Option<Vec<(&'static str, std::time::Duration)>> {
        self.delta_open_timings.as_deref().map(|t| {
            vec![
                ("total", t.total),
                ("suffix_replay", t.suffix_replay),
                ("prefix_verify", t.prefix_verify),
                ("runs_verify", t.runs_verify),
                ("adoption", t.adoption),
            ]
        })
    }

    /// Experimental: lists leftovers this store may remove, without removing
    /// anything. See [`Self::cleanup_delta_orphans`].
    #[doc(hidden)]
    pub fn delta_orphans(&self) -> io::Result<DeltaOrphans> {
        let mut state = self.write()?;
        self.find_orphans(&mut state)
    }

    /// Experimental: removes delta-run files and abandoned stages left by an
    /// interrupted publication, merge or open. Under the writer gate and the
    /// exclusive store lock, it first requires the manifest on disk to equal
    /// this handle's verified selection. It removes only regular files named
    /// exactly like this store's runs that the manifest does not select and
    /// no snapshot of this handle still reads, and stages recognized by their
    /// ownership markers. Anything else with a run suffix is reported as
    /// skipped and left alone. Repeating the call is harmless.
    #[doc(hidden)]
    pub fn cleanup_delta_orphans(&self) -> io::Result<DeltaOrphans> {
        let mut state = self.write()?;
        let found = self.find_orphans(&mut state)?;
        for run in &found.runs {
            std::fs::remove_file(run)?;
        }
        if !found.stages.is_empty() {
            crate::cleanup_abandoned_staging(&self.path)?;
        }
        crate::directory::sync_existing(&self.path)?;
        self.remeasure_delta_quota()?;
        Ok(found)
    }

    fn find_orphans(&self, state: &mut State) -> io::Result<DeltaOrphans> {
        if !self.delta_mode {
            return Err(unsupported("delta runs need open_managed_with_deltas"));
        }
        if selection::load_with_deltas(&self.path)? != state.selection {
            return Err(record::invalid_data(
                "managed selection changed; refusing to clean up",
            ));
        }
        state.retired_runs.retain(|(_, run)| run.strong_count() > 0);
        let mut keep: Vec<std::path::PathBuf> = state
            .selection
            .as_ref()
            .and_then(|selected| selected.deltas.as_ref())
            .map(|chain| chain.runs.iter().map(|run| run.path.clone()).collect())
            .unwrap_or_default();
        keep.extend(state.retired_runs.iter().map(|(path, _)| path.clone()));
        keep.extend(
            self.delta_capacity
                .staging
                .lock()
                .map_err(|_| io::Error::other("delta staging registry poisoned"))?
                .iter()
                .cloned(),
        );
        let mut found = DeltaOrphans::default();
        for entry in std::fs::read_dir(&self.path)? {
            let entry = entry?;
            let name = entry.file_name();
            let Some(name) = name.to_str() else {
                continue;
            };
            let path = self.path.join(name);
            if name.starts_with(".emda-stage-") {
                found.stages.push(path);
                continue;
            }
            if name.ends_with(".emda-base") {
                let selected_base = state
                    .selection
                    .as_ref()
                    .is_some_and(|selected| selected.checkpoint == path);
                let regular = std::fs::symlink_metadata(&path)?.file_type().is_file();
                let snapshots = self
                    .snapshot_budget
                    .lock()
                    .map_err(|_| io::Error::other("checkpoint snapshot budget poisoned"))?
                    .active();
                if !regular || !is_base_name(name) {
                    found.skipped.push(path);
                } else if !selected_base && !keep.contains(&path) && snapshots == 0 {
                    found.runs.push(path);
                }
                continue;
            }
            if !name.ends_with(".emda-run") {
                continue;
            }
            let regular = std::fs::symlink_metadata(&path)?.file_type().is_file();
            if !regular || !is_run_name(name) {
                found.skipped.push(path);
            } else if !keep.contains(&path) {
                found.runs.push(path);
            }
        }
        found.runs.sort();
        found.stages.sort();
        found.skipped.sort();
        Ok(found)
    }

    /// Experimental: the number of published delta runs on this handle.
    #[doc(hidden)]
    pub fn delta_runs(&self) -> io::Result<usize> {
        Ok(self.read()?.view.deltas.len())
    }
}

#[cfg(test)]
mod tests;
