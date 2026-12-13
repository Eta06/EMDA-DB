//! Read-only checkpoint plus bounded, validated log-suffix replay.
use crate::checkpoint_view::{CheckpointView, CheckpointViewLimits, PreparedCheckpoint};
use crate::log::{Log, ValueLocation};
use crate::record;
use crate::{Entry, MAX_SCAN_BYTES, MAX_SCAN_ENTRIES};
use std::borrow::Cow;
use std::collections::BTreeMap;
use std::io;
use std::ops::Bound::{Excluded, Unbounded};
use std::ops::ControlFlow;
use std::path::Path;
use std::sync::Arc;

pub(crate) mod key_scan;

/// Maximum suffix bytes replayed by one recovered checkpoint view.
pub const MAX_RECOVERED_VIEW_TAIL_BYTES: u64 = 64 * 1024 * 1024;
/// Maximum distinct keys recorded in one recovered checkpoint overlay.
pub const MAX_RECOVERED_VIEW_TAIL_KEYS: usize = 16_384;
/// Maximum combined key bytes recorded in one recovered checkpoint overlay.
pub const MAX_RECOVERED_VIEW_TAIL_KEY_BYTES: usize = 4 * 1024 * 1024;

/// Per-open logical admission limits for a read-only recovered checkpoint.
/// These do not cover all allocations, elapsed time or other project files.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct RecoveredViewLimits {
    /// Maximum raw bytes in the replayed suffix.
    pub max_tail_bytes: u64,
    /// Maximum distinct suffix keys, including tombstones.
    pub max_tail_keys: usize,
    /// Maximum combined bytes of suffix keys.
    pub max_tail_key_bytes: usize,
    /// Optional maximum length of the entire log, including old history.
    pub max_log_bytes: Option<u64>,
    /// Maximum checkpoint file length and retained block-directory entries.
    pub checkpoint_view: CheckpointViewLimits,
}

impl Default for RecoveredViewLimits {
    fn default() -> Self {
        Self {
            max_tail_bytes: MAX_RECOVERED_VIEW_TAIL_BYTES,
            max_tail_keys: MAX_RECOVERED_VIEW_TAIL_KEYS,
            max_tail_key_bytes: MAX_RECOVERED_VIEW_TAIL_KEY_BYTES,
            max_log_bytes: None,
            checkpoint_view: CheckpointViewLimits::default(),
        }
    }
}

/// A read-only checkpoint view with its witnessed log suffix replayed.
///
/// It keeps a bounded in-memory overlay of suffix keys, verifies every suffix
/// record, and holds a shared advisory store lock. Cooperating writers cannot
/// coexist with it. Opening rejects any bytes beyond the witnessed boundary;
/// use a writable store to recover an unacknowledged complete tail first.
/// The independently trusted checkpoint digest and full prefix-hashing costs
/// of `CheckpointView` still apply. This is not a writable disk-backed index.
pub struct RecoveredCheckpointView {
    pub(crate) base: CheckpointView,
    /// Experimental verified delta runs above the base, oldest first. The
    /// overlay, `tail_bytes` and `tail_operations` cover only the log after
    /// the newest run.
    pub(crate) deltas: Arc<Vec<Arc<DeltaRun>>>,
    pub(crate) overlay: Arc<BTreeMap<Arc<[u8]>, Option<ValueLocation>>>,
    pub(crate) tail_bytes: u64,
    pub(crate) tail_operations: u64,
}

// All locations refer to immutable committed bytes in this exact log.
// The reader owns any inline bytes and never consults a newer index.
pub(crate) struct BulkRead {
    log: Arc<Log>,
    locations: Vec<Option<ValueLocation>>,
    inline: Vec<Option<Vec<u8>>>,
}

impl BulkRead {
    pub(crate) fn finish(self) -> io::Result<Vec<Option<Vec<u8>>>> {
        let mut values = self.log.read_many_locations::<true>(&self.locations)?;
        for (value, inline) in values.iter_mut().zip(self.inline) {
            if inline.is_some() {
                *value = inline;
            }
        }
        Ok(values)
    }
}

type ChangeRange<'a> = std::collections::btree_map::Range<'a, Arc<[u8]>, Option<ValueLocation>>;
type DeltaRun = crate::checkpoint_store::delta_blocks::BlockRun;
/// One merged change: a key and its location, `None` for a tombstone.
type Change = (Arc<[u8]>, Option<ValueLocation>);
type RunEntries = Arc<Vec<crate::checkpoint_store::delta_blocks::RunEntry>>;

/// A position in one delta run, reading and verifying one block at a time.
#[derive(Clone)]
struct RunCursor {
    run: Arc<DeltaRun>,
    block: usize,
    entries: RunEntries,
    position: usize,
}

impl RunCursor {
    fn new(run: Arc<DeltaRun>, after: Option<&[u8]>) -> Self {
        let block = run.seek_block(after);
        Self {
            run,
            block,
            entries: Arc::new(Vec::new()),
            position: 0,
        }
    }

    // The next entry above `after` and below `before`, loading blocks on
    // demand; `Ok(None)` at the end of the range.
    fn peek(
        &mut self,
        after: Option<&[u8]>,
        before: Option<&[u8]>,
    ) -> io::Result<Option<&crate::checkpoint_store::delta_blocks::RunEntry>> {
        loop {
            while let Some((key, _)) = self.entries.get(self.position) {
                if after.is_some_and(|after| &key[..] <= after) {
                    self.position += 1;
                    continue;
                }
                if before.is_some_and(|before| &key[..] >= before) {
                    return Ok(None);
                }
                return Ok(self.entries.get(self.position));
            }
            if self.block >= self.run.block_count() {
                return Ok(None);
            }
            self.entries = Arc::new(self.run.read_block(self.block)?);
            self.block += 1;
            self.position = 0;
        }
    }
}

/// The overlay and delta runs merged in key order. For a key present in
/// several sources the newest wins: the overlay, then the newest run.
/// A run read error ends the stream and is reported by `take_error`;
/// clones used only for read-ahead hints keep their own errors.
pub(crate) struct MergedChanges<'a> {
    overlay: std::iter::Peekable<ChangeRange<'a>>,
    // Newest first.
    runs: Vec<RunCursor>,
    after: Option<&'a [u8]>,
    before: Option<&'a [u8]>,
    peeked: Option<Option<Change>>,
    error: Option<io::Error>,
}

impl Clone for MergedChanges<'_> {
    fn clone(&self) -> Self {
        Self {
            overlay: self.overlay.clone(),
            runs: self.runs.clone(),
            after: self.after,
            before: self.before,
            peeked: self.peeked.clone(),
            error: None,
        }
    }
}

impl MergedChanges<'_> {
    // The merge has already sought every run past the lower bound before
    // yielding a change. Stop hints when any run needs its next block:
    // loading it here would decode it again on the real cursor, and ignoring
    // that run could expose an older location. Count tombstones too.
    fn read_ahead(&self) -> impl Iterator<Item = Change> + '_ {
        let mut hints = self.clone();
        std::iter::from_fn(move || {
            if hints.runs.iter().any(|cursor| {
                cursor.position == cursor.entries.len() && cursor.block < cursor.run.block_count()
            }) {
                return None;
            }
            hints.next()
        })
        .take(crate::log::SCAN_READ_AHEAD_MAX_PEEK)
    }

    pub(crate) fn take_error(&mut self) -> io::Result<()> {
        self.error.take().map_or(Ok(()), Err)
    }

    pub(crate) fn failed(&self) -> bool {
        self.error.is_some()
    }

    pub(crate) fn peek(&mut self) -> Option<&(Arc<[u8]>, Option<ValueLocation>)> {
        if self.peeked.is_none() {
            let next = self.advance();
            self.peeked = Some(next);
        }
        self.peeked.as_ref().and_then(Option::as_ref)
    }
}

impl Iterator for MergedChanges<'_> {
    type Item = (Arc<[u8]>, Option<ValueLocation>);

    fn next(&mut self) -> Option<Self::Item> {
        match self.peeked.take() {
            Some(peeked) => peeked,
            None => self.advance(),
        }
    }
}

impl MergedChanges<'_> {
    fn advance(&mut self) -> Option<(Arc<[u8]>, Option<ValueLocation>)> {
        if self.error.is_some() {
            return None;
        }
        // The smallest next key over every source.
        let mut smallest: Option<Arc<[u8]>> = self.overlay.peek().map(|(key, _)| Arc::clone(key));
        for cursor in &mut self.runs {
            match cursor.peek(self.after, self.before) {
                Ok(Some((key, _))) => {
                    if smallest.as_ref().is_none_or(|best| key[..] < best[..]) {
                        smallest = Some(Arc::from(&key[..]));
                    }
                }
                Ok(None) => {}
                Err(error) => {
                    self.error = Some(error);
                    return None;
                }
            }
        }
        let key = smallest?;
        // Newest first: the overlay, then runs from newest to oldest.
        let mut chosen = None;
        if self.overlay.peek().is_some_and(|(k, _)| k[..] == key[..]) {
            chosen = self.overlay.next().map(|(_, location)| *location);
        }
        for cursor in &mut self.runs {
            // Already peeked without error above.
            if let Ok(Some((k, location))) = cursor.peek(self.after, self.before) {
                if k[..] == key[..] {
                    if chosen.is_none() {
                        chosen = Some(*location);
                    }
                    cursor.position += 1;
                }
            }
        }
        Some((key, chosen.expect("a source held the smallest key")))
    }
}

pub(crate) struct ReplayedSuffix {
    overlay: BTreeMap<Arc<[u8]>, Option<ValueLocation>>,
    bytes: u64,
    operations: u64,
    pub(crate) adoption_digest: Option<[u8; 32]>,
}

impl ReplayedSuffix {
    pub(crate) fn attach(self, base: CheckpointView) -> RecoveredCheckpointView {
        RecoveredCheckpointView {
            base,
            deltas: Arc::new(Vec::new()),
            overlay: Arc::new(self.overlay),
            tail_bytes: self.bytes,
            tail_operations: self.operations,
        }
    }
}

impl RecoveredCheckpointView {
    /// Opens using the public hard limits for suffix bytes, keys and key bytes.
    pub fn open(
        path: impl AsRef<Path>,
        checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
    ) -> io::Result<Self> {
        Self::open_with_limits(
            path,
            checkpoint,
            trusted_digest,
            MAX_RECOVERED_VIEW_TAIL_BYTES,
            MAX_RECOVERED_VIEW_TAIL_KEYS,
            MAX_RECOVERED_VIEW_TAIL_KEY_BYTES,
        )
    }

    /// Opens with caller-selected limits no higher than the public hard caps.
    /// Limits cover the raw suffix and distinct touched key bytes, including
    /// tombstones; they are not a total process-memory or recovery-time bound.
    pub fn open_with_limits(
        path: impl AsRef<Path>,
        checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
        max_tail_bytes: u64,
        max_tail_keys: usize,
        max_tail_key_bytes: usize,
    ) -> io::Result<Self> {
        Self::open_with_options(
            path,
            checkpoint,
            trusted_digest,
            RecoveredViewLimits {
                max_tail_bytes,
                max_tail_keys,
                max_tail_key_bytes,
                ..Default::default()
            },
        )
    }

    /// Opens with suffix, checkpoint and optional whole-log admission limits.
    /// The whole-log cap and witnessed length are checked before opening the
    /// checkpoint. The suffix byte cap can reject from its declared boundary
    /// before entry traversal. An admitted open verifies the checkpoint and
    /// log. Limits must be reapplied on reopen and bound logical resources.
    pub fn open_with_options(
        path: impl AsRef<Path>,
        checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
        limits: RecoveredViewLimits,
    ) -> io::Result<Self> {
        Self::open_using(
            path.as_ref(),
            checkpoint.as_ref(),
            trusted_digest,
            limits,
            None,
            None,
        )
    }

    /// Also limits the number of suffix mutations, counting every batch child.
    /// A zero limit admits an empty suffix. Rejected suffixes can skip hashing
    /// the covered prefix. Every successful open still verifies that prefix.
    pub fn open_with_suffix_operation_limit(
        path: impl AsRef<Path>,
        checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
        limits: RecoveredViewLimits,
        max_tail_operations: u64,
    ) -> io::Result<Self> {
        Self::open_using(
            path.as_ref(),
            checkpoint.as_ref(),
            trusted_digest,
            limits,
            Some(max_tail_operations),
            None,
        )
    }

    /// Bound the combined logical checkpoint scan, log prefix verification
    /// and witnessed suffix replay. Admission precedes traversal of the
    /// checkpoint entries. An optional suffix operation cap counts batch
    /// children separately. Metadata, framing probes, physical I/O retries
    /// and later reads are outside the scan ceiling.
    pub fn open_with_total_recovery_scan_limit(
        path: impl AsRef<Path>,
        checkpoint: impl AsRef<Path>,
        trusted_digest: &[u8; 32],
        limits: RecoveredViewLimits,
        max_tail_operations: Option<u64>,
        max_total_scan_bytes: u64,
    ) -> io::Result<Self> {
        Self::open_using(
            path.as_ref(),
            checkpoint.as_ref(),
            trusted_digest,
            limits,
            max_tail_operations,
            Some(max_total_scan_bytes),
        )
    }

    fn open_using(
        path: &Path,
        checkpoint: &Path,
        trusted_digest: &[u8; 32],
        limits: RecoveredViewLimits,
        max_tail_operations: Option<u64>,
        max_total_scan_bytes: Option<u64>,
    ) -> io::Result<Self> {
        Self::validate_limits(
            limits.max_tail_bytes,
            limits.max_tail_keys,
            limits.max_tail_key_bytes,
        )?;
        let prepared = CheckpointView::prepare_shared(
            path,
            checkpoint,
            trusted_digest,
            limits.checkpoint_view,
            limits.max_log_bytes,
            crate::checkpoint_view::TailAdmission::Witnessed {
                max_tail_bytes: limits.max_tail_bytes,
                max_total_scan_bytes,
            },
        )?;
        let suffix = Self::replay_prepared(
            &prepared,
            limits.max_tail_bytes,
            limits.max_tail_keys,
            limits.max_tail_key_bytes,
            max_tail_operations,
        )?;
        let (base, _) = prepared.verify()?;
        Ok(suffix.attach(base))
    }

    pub(crate) fn validate_limits(
        max_tail_bytes: u64,
        max_tail_keys: usize,
        max_tail_key_bytes: usize,
    ) -> io::Result<()> {
        if max_tail_bytes > MAX_RECOVERED_VIEW_TAIL_BYTES
            || max_tail_keys > MAX_RECOVERED_VIEW_TAIL_KEYS
            || max_tail_key_bytes > MAX_RECOVERED_VIEW_TAIL_KEY_BYTES
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "recovered view limits exceed supported maximum",
            ));
        }
        Ok(())
    }

    pub(crate) fn from_base(
        base: CheckpointView,
        max_tail_bytes: u64,
        max_tail_keys: usize,
        max_tail_key_bytes: usize,
        max_tail_operations: Option<u64>,
    ) -> io::Result<Self> {
        let boundary = base.witnessed_boundary;
        let length = base.log.len()?;
        crate::checkpoint::check_witnessed_length(length, boundary)?;
        let suffix = Self::replay_suffix(
            &base.log,
            base.log_boundary()..length,
            boundary,
            max_tail_bytes,
            max_tail_keys,
            max_tail_key_bytes,
            max_tail_operations,
        )?;
        Ok(suffix.attach(base))
    }

    // Admission failures stop before hashing older log bytes. The prepared
    // checkpoint admits the range and boundary for the caller's lock mode.
    // A writer still rebinds any unwitnessed bytes before adopting them.
    pub(crate) fn replay_prepared(
        prepared: &PreparedCheckpoint,
        max_tail_bytes: u64,
        max_tail_keys: usize,
        max_tail_key_bytes: usize,
        max_tail_operations: Option<u64>,
    ) -> io::Result<ReplayedSuffix> {
        let (log, range, boundary) = prepared.suffix();
        Self::replay_suffix(
            log,
            range,
            boundary,
            max_tail_bytes,
            max_tail_keys,
            max_tail_key_bytes,
            max_tail_operations,
        )
    }

    /// Replays the prepared suffix from `start`, the newest delta boundary
    /// or the base boundary, to the end of the admitted log.
    pub(crate) fn replay_prepared_from(
        prepared: &PreparedCheckpoint,
        start: u64,
        max_tail_bytes: u64,
        max_tail_keys: usize,
        max_tail_key_bytes: usize,
        max_tail_operations: Option<u64>,
    ) -> io::Result<ReplayedSuffix> {
        let (log, range, boundary) = prepared.suffix();
        if start < range.start || start > range.end || start > boundary.max(range.start) {
            return Err(record::invalid_data(
                "suffix start is outside the admitted log",
            ));
        }
        Self::replay_suffix(
            log,
            start..range.end,
            boundary,
            max_tail_bytes,
            max_tail_keys,
            max_tail_key_bytes,
            max_tail_operations,
        )
    }

    fn replay_suffix(
        log: &Log,
        range: std::ops::Range<u64>,
        boundary: u64,
        max_tail_bytes: u64,
        max_tail_keys: usize,
        max_tail_key_bytes: usize,
        max_tail_operations: Option<u64>,
    ) -> io::Result<ReplayedSuffix> {
        Self::validate_limits(max_tail_bytes, max_tail_keys, max_tail_key_bytes)?;
        let tail_bytes =
            crate::checkpoint::checked_tail_bytes(range.end, range.start, max_tail_bytes)?;
        let mut overlay = BTreeMap::<Arc<[u8]>, Option<ValueLocation>>::new();
        let mut key_bytes = 0_usize;
        let mut tail_operations = 0_u64;
        let visit = |key: Cow<'_, [u8]>, location| {
            // Each mutation consumes bytes in the admitted log range.
            tail_operations += 1;
            if let Some(existing) = overlay.get_mut(key.as_ref()) {
                *existing = location;
                return Ok(());
            }
            if overlay.len() >= max_tail_keys {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidInput,
                    "recovered view suffix key limit exceeded",
                ));
            }
            key_bytes = key_bytes
                .checked_add(key.len())
                .filter(|bytes| *bytes <= max_tail_key_bytes)
                .ok_or_else(|| {
                    io::Error::new(
                        io::ErrorKind::InvalidInput,
                        "recovered view suffix key byte limit exceeded",
                    )
                })?;
            overlay.insert(Arc::from(key.as_ref()), location);
            Ok(())
        };
        let adoption_digest = log.visit_checkpoint_suffix(
            range.start,
            range.end,
            boundary,
            max_tail_operations,
            visit,
        )?;
        if log.len()? != range.end {
            return Err(record::invalid_data(
                "log length changed while opening recovered view",
            ));
        }
        Ok(ReplayedSuffix {
            overlay,
            bytes: tail_bytes,
            operations: tail_operations,
            adoption_digest,
        })
    }

    /// Number of raw suffix bytes validated at open.
    pub fn tail_bytes(&self) -> u64 {
        self.tail_bytes
    }

    /// Number of checkpoint index blocks retained in the view's directory.
    pub fn checkpoint_block_count(&self) -> usize {
        self.base.block_count()
    }

    /// Number of distinct suffix keys retained, including tombstones.
    pub fn overlay_keys(&self) -> usize {
        self.overlay.len()
    }

    /// Reads one key from the recovered checkpoint and suffix.
    pub fn get(&self, key: &[u8]) -> io::Result<Option<Vec<u8>>> {
        self.get_admitted(key, |_| Ok(()))
    }

    pub(crate) fn get_admitted(
        &self,
        key: &[u8],
        mut admit: impl FnMut(usize) -> io::Result<()>,
    ) -> io::Result<Option<Vec<u8>>> {
        record::validate_key(key)?;
        // The overlay and runs hold locations only; a base entry may carry
        // its value inline.
        if let Some(location) = self.suffix_location(key)? {
            return location
                .map(|location| {
                    admit(location.length())?;
                    self.base.log.read(location)
                })
                .transpose();
        }
        self.base.get_admitted(key, admit)
    }

    pub(crate) fn location(&self, key: &[u8]) -> io::Result<Option<ValueLocation>> {
        match self.suffix_location(key)? {
            Some(location) => Ok(location),
            None => self.base.location(key),
        }
    }

    /// The newest change to `key` above the base: `None` when neither the
    /// overlay nor a delta run has it, `Some(None)` for a tombstone. A run
    /// read or verification error is returned, never skipped.
    pub(crate) fn suffix_location(&self, key: &[u8]) -> io::Result<Option<Option<ValueLocation>>> {
        if let Some(location) = self.overlay.get(key) {
            return Ok(Some(*location));
        }
        for run in self.deltas.iter().rev() {
            if let Some(location) = run.get(key)? {
                return Ok(Some(location));
            }
        }
        Ok(None)
    }

    /// For read-ahead hints only: the overlay's change, `Ok(None)` when no
    /// suffix source can hold the key, and `Err(())` when only a delta run
    /// could answer, in which case the caller stops hinting.
    pub(crate) fn overlay_hint(&self, key: &[u8]) -> Result<Option<Option<ValueLocation>>, ()> {
        match self.overlay.get(key) {
            Some(location) => Ok(Some(*location)),
            None if self.deltas.is_empty() => Ok(None),
            None => Err(()),
        }
    }

    /// The log offset where the overlay starts: the newest delta boundary,
    /// or the base checkpoint's boundary.
    pub(crate) fn suffix_start(&self) -> u64 {
        self.deltas
            .last()
            .map_or_else(|| self.base.log_boundary(), |run| run.header.boundary)
    }

    /// Changes strictly between `after` and `before`; each run seeks to the
    /// block holding `after` instead of reading from its start.
    pub(crate) fn merged_changes<'a>(
        &'a self,
        after: Option<&'a [u8]>,
        before: Option<&'a [u8]>,
    ) -> MergedChanges<'a> {
        let bounds = (
            after.map_or(Unbounded, Excluded),
            before.map_or(Unbounded, Excluded),
        );
        MergedChanges {
            overlay: self.overlay.range::<[u8], _>(bounds).peekable(),
            runs: self
                .deltas
                .iter()
                .rev()
                .map(|run| RunCursor::new(Arc::clone(run), after))
                .collect(),
            after,
            before,
            peeked: None,
            error: None,
        }
    }

    // Public callers validate all key lengths and the key count before
    // capturing the view. Preserve input order for admission and errors.
    pub(crate) fn prepare_many(
        &self,
        keys: &[&[u8]],
        max_value_bytes: usize,
    ) -> io::Result<BulkRead> {
        let mut remaining = max_value_bytes;
        let mut deferred = Vec::new();
        let mut size = 0_usize;
        let mut locations = Vec::with_capacity(keys.len());
        let mut inline = Vec::with_capacity(keys.len());
        let mut lookup = self.base.lookup();
        for key in keys {
            let (location, value) = match self.suffix_location(key)? {
                Some(location) => (location, None),
                None => lookup.point_entry(key)?,
            };
            let length = location.map_or(0, |entry| entry.length());
            size = size
                .checked_add(key.len() + length)
                .filter(|bytes| *bytes <= MAX_SCAN_BYTES)
                .ok_or_else(|| {
                    io::Error::new(io::ErrorKind::InvalidInput, "bulk read exceeds 32 MiB")
                })?;
            remaining = remaining
                .checked_sub(length)
                .ok_or(io::ErrorKind::QuotaExceeded)?;
            // Inline slices borrow the lookup buffer only until the next key.
            // If the extra limit can bind, defer copies until the whole batch
            // fits. Ordinary reads retain their single pass.
            if value.is_some() && max_value_bytes < MAX_SCAN_BYTES {
                deferred.push(locations.len());
                locations.push(location);
                inline.push(None);
            } else {
                locations.push(if value.is_some() { None } else { location });
                inline.push(value.map(<[u8]>::to_vec));
            }
        }
        for i in deferred {
            let (location, value) = lookup.point_entry(keys[i])?;
            if location != locations[i] || value.is_none() {
                return Err(record::invalid_data("inline checkpoint entry changed"));
            }
            inline[i] = value.map(<[u8]>::to_vec);
            locations[i] = None;
        }
        Ok(BulkRead {
            log: Arc::clone(&self.base.log),
            locations,
            inline,
        })
    }

    /// Scans recovered keys in bytewise order with exclusive optional bounds.
    /// Each page has the same entry and byte caps as `Store::scan`.
    /// Like `get`, scans can use verified inline checkpoint values without
    /// rechecking their log copies. A scan is not a log integrity audit.
    pub fn scan(
        &self,
        after: Option<&[u8]>,
        before: Option<&[u8]>,
        limit: usize,
    ) -> io::Result<Vec<Entry>> {
        self.scan_page::<true>(after, before, limit, |_, _| true)
    }

    pub(crate) fn scan_admitted(
        &self,
        after: Option<&[u8]>,
        before: Option<&[u8]>,
        limit: usize,
        admit: impl FnMut(&[u8], usize) -> bool,
    ) -> io::Result<Vec<Entry>> {
        self.scan_page::<false>(after, before, limit, admit)
    }

    fn scan_page<const PREFETCH: bool>(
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
        let mut bytes = 0_usize;
        let mut read_ahead = crate::log::LogReadAhead::new(&self.base.log);
        #[cfg(target_os = "linux")]
        let mut hints = ScanHints::new(PREFETCH && limit >= 64);
        self.visit_scan_entries(after, before, |key, location, inline, peek| {
            let size = key.len() + location.length();
            if result.len() == limit
                || bytes + size > MAX_SCAN_BYTES
                || !admit(key, location.length())
            {
                return Ok(ControlFlow::Break(()));
            }
            if let Some(value) = inline {
                bytes += size;
                result.push((key.to_vec(), value.to_vec()));
                return Ok(ControlFlow::Continue(()));
            }
            #[cfg(target_os = "linux")]
            if hints.queue(&self.base.log, location, &mut result)? {
                bytes += size;
                result.push((key.to_vec(), Vec::new()));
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
            bytes += size;
            result.push((key.to_vec(), value));
            Ok(ControlFlow::Continue(()))
        })?;
        #[cfg(target_os = "linux")]
        hints.finish(&self.base.log, &mut result)?;
        Ok(result)
    }

    // Merge verified locations without loading values or materializing the
    // complete base index. Callers validate public scan bounds beforehand.
    pub(crate) fn visit_entries(
        &self,
        after: Option<&[u8]>,
        before: Option<&[u8]>,
        mut visit: impl FnMut(&[u8], ValueLocation) -> io::Result<ControlFlow<()>>,
    ) -> io::Result<()> {
        self.visit_entries_with_peek(after, before, |key, location, _| visit(key, location))
    }

    pub(crate) fn visit_entries_with_peek(
        &self,
        after: Option<&[u8]>,
        before: Option<&[u8]>,
        mut visit: impl FnMut(
            &[u8],
            ValueLocation,
            crate::log::LocationPeek<'_>,
        ) -> io::Result<ControlFlow<()>>,
    ) -> io::Result<()> {
        self.visit_scan_entries(after, before, |key, location, _, peek| {
            visit(key, location, peek)
        })
    }

    fn visit_scan_entries(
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
        let mut updates = self.merged_changes(after, before);
        let mut stopped = false;
        self.base.visit_entries_with_peek(
            after,
            before,
            |base_key, base_location, inline, base_peek| {
                while updates
                    .peek()
                    .is_some_and(|(key, _)| key.as_ref() < base_key)
                {
                    let (key, location) = updates.next().expect("peeked change");
                    if let Some(location) = location {
                        let mut peek = |push: &mut dyn FnMut(ValueLocation) -> bool| {
                            for (next_key, next_loc) in updates.read_ahead() {
                                if next_key.as_ref() >= base_key {
                                    break;
                                }
                                if let Some(next_loc) = next_loc {
                                    if !push(next_loc) {
                                        return;
                                    }
                                }
                            }
                            if inline.is_none() && push(base_location) {
                                base_peek(push);
                            }
                        };
                        if visit(&key, location, None, &mut peek)?.is_break() {
                            stopped = true;
                            return Ok(ControlFlow::Break(()));
                        }
                    }
                }
                // A run that failed to read must not let older data show.
                if updates.failed() {
                    return Err(updates.take_error().expect_err("failed"));
                }
                let (chosen, from_suffix) = if updates
                    .peek()
                    .is_some_and(|(key, _)| key.as_ref() == base_key)
                {
                    (updates.next().expect("peeked change").1, true)
                } else {
                    (Some(base_location), false)
                };
                if let Some(location) = chosen {
                    let mut peek = |push: &mut dyn FnMut(ValueLocation) -> bool| {
                        if from_suffix {
                            for (_, next_loc) in updates.read_ahead() {
                                if let Some(next_loc) = next_loc {
                                    if !push(next_loc) {
                                        return;
                                    }
                                }
                            }
                        } else {
                            base_peek(push);
                        }
                    };
                    // An overlay or delta hit supersedes both the location and its inline copy.
                    let value = if from_suffix { None } else { inline };
                    if visit(base_key, location, value, &mut peek)?.is_break() {
                        stopped = true;
                        return Ok(ControlFlow::Break(()));
                    }
                }
                Ok(ControlFlow::Continue(()))
            },
        )?;
        if !stopped {
            while let Some((key, location)) = updates.next() {
                if let Some(location) = location {
                    let mut peek = |push: &mut dyn FnMut(ValueLocation) -> bool| {
                        for (_, next_loc) in updates.read_ahead() {
                            if let Some(next_loc) = next_loc {
                                if !push(next_loc) {
                                    break;
                                }
                            }
                        }
                    };
                    if visit(&key, location, None, &mut peek)?.is_break() {
                        break;
                    }
                }
            }
        }
        updates.take_error()?;
        Ok(())
    }
}

// Keep the existing sequential read-ahead path for clustered reads and warm
// pages. For slow, scattered pages, let Linux overlap a bounded window of
// independent reads. Hints cannot supply a value: each location still passes
// through Log::read, in key order. No work crosses the page boundary.
#[cfg(target_os = "linux")]
struct ScanHints {
    started: Option<std::time::Instant>,
    previous: Option<u64>,
    scattered: usize,
    file: Option<Arc<std::fs::File>>,
    pending: Vec<(usize, ValueLocation)>,
}

#[cfg(target_os = "linux")]
impl ScanHints {
    const WINDOW: usize = 32;

    fn new(enabled: bool) -> Self {
        Self {
            started: enabled.then(std::time::Instant::now),
            previous: None,
            scattered: 0,
            file: None,
            pending: Vec::new(),
        }
    }

    fn queue(&mut self, log: &Log, loc: ValueLocation, entries: &mut [Entry]) -> io::Result<bool> {
        if let Some(start) = self.started {
            if self
                .previous
                .replace(loc.offset)
                .is_some_and(|prev| prev.abs_diff(loc.offset) > 65536)
            {
                self.scattered += 1;
            }
            if entries.len() >= 8 {
                self.started = None;
                if self.scattered >= 6 && start.elapsed().as_micros() >= 200 {
                    self.file = log.scan_file();
                }
            }
        }
        let Some(file) = &self.file else {
            return Ok(false);
        };
        if loc.length() > 4096 {
            self.finish(log, entries)?;
            return Ok(false);
        }
        if let Some(len) = std::num::NonZeroU64::new(loc.length() as u64) {
            let _ = rustix::fs::fadvise(
                file.as_ref(),
                loc.offset,
                Some(len),
                rustix::fs::Advice::WillNeed,
            );
        }
        if self.pending.len() == Self::WINDOW {
            self.finish(log, entries)?;
        }
        // Inline entries may be interleaved with pending log reads.
        self.pending.push((entries.len(), loc));
        Ok(true)
    }

    fn finish(&mut self, log: &Log, entries: &mut [Entry]) -> io::Result<()> {
        for (index, loc) in self.pending.drain(..) {
            entries[index].1 = log.read(loc)?;
        }
        Ok(())
    }
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn scan_hints_drain_in_order_and_propagate_checksum_errors() {
    let dir = tempfile::tempdir().unwrap();
    let store = crate::Store::open(dir.path()).unwrap();
    for i in 0..70_u8 {
        let size = match i {
            2 => 0,
            67 => 4097,
            _ => 64,
        };
        store.put(&[i], &vec![i; size]).unwrap();
    }
    drop(store);
    let (log, index) = Log::open(dir.path(), false).unwrap();
    let mut hints = ScanHints::new(false);
    hints.file = Some(Arc::new(
        std::fs::File::open(dir.path().join("records.log")).unwrap(),
    ));
    let mut result = Vec::new();
    for (i, &loc) in index.values().enumerate() {
        // Simulate inline hits amid queued misses, including an empty value.
        if matches!(i, 2 | 21 | 33 | 69) {
            result.push((vec![i as u8], log.read(loc).unwrap()));
            continue;
        }
        let queued = hints.queue(&log, loc, &mut result).unwrap();
        assert_eq!(queued, i != 67);
        let value = if queued {
            Vec::new()
        } else {
            log.read(loc).unwrap()
        };
        result.push((vec![i as u8], value));
    }
    hints.finish(&log, &mut result).unwrap();
    assert_eq!(result.len(), 70);
    for ((_, value), &loc) in result.iter().zip(index.values()) {
        assert_eq!(value, &log.read(loc).unwrap());
    }
    let mut corrupt = *index.values().next().unwrap();
    corrupt.checksum ^= 1;
    assert!(hints.queue(&log, corrupt, &mut result).unwrap());
    result.push((vec![70], Vec::new()));
    assert_eq!(
        hints.finish(&log, &mut result).unwrap_err().kind(),
        io::ErrorKind::InvalidData
    );
}
