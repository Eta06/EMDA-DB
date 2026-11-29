//! Optimistic, serializable point transactions over a bounded index snapshot.
use super::*;
use crate::record::batch::{
    BatchLayout, BatchOperation, MAX_ATOMIC_BATCH_BYTES, MAX_ATOMIC_BATCH_OPERATIONS,
};
pub use crate::transaction_budget::MAX_TRANSACTION_STAGED_TOTAL_BYTES;
use crate::transaction_budget::PendingReservation;
#[cfg(test)]
use crate::transaction_budget::TransactionBudget;
use std::fmt;
use std::time::Instant;

/// Validation and admission rules for a controlled transaction.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TransactionMode {
    /// Conflict on any intervening mutation.
    Conservative,
    /// Validate observed points and complete requested ranges.
    ReadSet,
    /// Read-set validation with FIFO admission among participating callers.
    ReadSetFifo,
}

/// An engine-detected deadline expiry or another transaction error.
#[derive(Debug)]
pub enum TimedTransactionError {
    /// The engine detected expiry before starting this transaction's commit.
    DeadlineExceeded,
    /// A callback, validation, admission, or I/O error. A commit I/O error can
    /// have an unknown outcome, including an I/O error of kind `TimedOut`.
    Operation(io::Error),
}

impl fmt::Display for TimedTransactionError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::DeadlineExceeded => {
                formatter.write_str("transaction deadline exceeded before commit")
            }
            Self::Operation(error) => write!(formatter, "transaction failed: {error}"),
        }
    }
}

impl std::error::Error for TimedTransactionError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::DeadlineExceeded => None,
            Self::Operation(error) => Some(error),
        }
    }
}

impl From<io::Error> for TimedTransactionError {
    fn from(error: io::Error) -> Self {
        Self::Operation(error)
    }
}

impl TimedTransactionError {
    pub(crate) fn into_io(self) -> io::Error {
        match self {
            Self::DeadlineExceeded => io::Error::new(io::ErrorKind::TimedOut, self),
            Self::Operation(error) => error,
        }
    }
}

fn check_deadline(deadline: Option<Instant>) -> Result<(), TimedTransactionError> {
    if deadline.is_some_and(|deadline| Instant::now() >= deadline) {
        Err(TimedTransactionError::DeadlineExceeded)
    } else {
        Ok(())
    }
}

fn classify_validation_snapshot_error(error: io::Error) -> TimedTransactionError {
    // Snapshot::read_index currently uses TimedOut only for expiry. If that
    // method gains other timeout sources, use a distinct expiry marker here.
    if error.kind() == io::ErrorKind::TimedOut {
        TimedTransactionError::DeadlineExceeded
    } else {
        TimedTransactionError::Operation(error)
    }
}

/// A process-local point transaction. Changes are staged until the callback
/// succeeds and commit validation completes; dropping it never commits.
///
/// Reads see the initial snapshot plus the transaction's own writes. The
/// default mode conflicts on every intervening mutation; the opt-in read-set
/// mode validates observed points and ranges instead. There is no automatic
/// retry, and external side effects are not rolled back.
pub struct Transaction<'a> {
    snapshot: Snapshot<'a>,
    staged: BTreeMap<Vec<u8>, Option<Vec<u8>>>,
    encoded_bytes: usize,
    read_set: Option<Mutex<super::read_set::ReadSet>>,
    cancellation: Option<crate::CancellationToken>,
}

impl Drop for Transaction<'_> {
    fn drop(&mut self) {
        // Discard staged data before making its reservation available again.
        self.staged.clear();
        if self.encoded_bytes > 4 {
            self.snapshot
                .borrowed_store()
                .transaction_budget
                .lock()
                .unwrap_or_else(|poison| poison.into_inner())
                .release(self.encoded_bytes - 4);
        }
    }
}

// Checks a transaction's observations against the published index.
fn validate(
    snapshot: &Snapshot<'_>,
    read_set: &Option<Mutex<super::read_set::ReadSet>>,
    current: &Inner,
) -> Result<(), TimedTransactionError> {
    let same_generation = current.generation == snapshot.generation
        && current.log_generation == snapshot.log_generation;
    let valid = if let Some(read_set) = read_set {
        let read_set = read_set
            .lock()
            .map_err(|_| io::Error::other("transaction read set poisoned"))?;
        if same_generation {
            true
        } else {
            let snapshot = snapshot
                .read_index()
                .map_err(classify_validation_snapshot_error)?;
            read_set.matches(
                &snapshot.index,
                &current.index,
                snapshot.log_generation,
                current.log_generation,
            )?
        }
    } else {
        same_generation
    };
    if !valid {
        return Err(crate::transaction_conflict::conflict(
            "transaction conflict: observed state changed since snapshot",
        )
        .into());
    }
    Ok(())
}

impl Transaction<'_> {
    #[cfg(feature = "packed-sql")]
    pub(crate) fn packed_snapshot_token(&self) -> (u64, Option<crate::log::GenerationId>) {
        (self.snapshot.generation, self.snapshot.log_generation)
    }

    #[cfg(feature = "packed-sql")]
    pub(crate) fn inspect_projection_log<T>(
        &self,
        inspect: impl FnOnce(&Arc<crate::log::Log>, u64) -> io::Result<T>,
    ) -> io::Result<Option<T>> {
        let store = self.snapshot.borrowed_store();
        let writer = match store.writes.try_write_for(std::time::Duration::ZERO) {
            Ok(guard) => guard,
            Err(std::sync::TryLockError::WouldBlock) => return Ok(None),
            Err(std::sync::TryLockError::Poisoned(_)) => {
                return Err(io::Error::other("write barrier poisoned"));
            }
        };
        let current = store.read()?;
        if store.commits.failed() {
            return Err(super::uncertain_error());
        }
        if self.packed_snapshot_token() != (current.generation, current.log_generation)
            || current.log_generation.is_none()
            || !self.staged.is_empty()
        {
            return Ok(None);
        }
        let log = Arc::clone(current.log.as_ref().expect("active log"));
        let end = log.len()?;
        log.verify_witness_at(end)?;
        // Writers only append beyond this witnessed boundary. Retaining the
        // log also keeps this generation readable across an online switch.
        drop(current);
        drop(writer);
        inspect(&log, end).map(Some)
    }

    #[cfg(feature = "packed-sql")]
    pub(crate) fn observe_packed_range(
        &self,
        token: (u64, Option<crate::log::GenerationId>),
        after: &[u8],
        before: &[u8],
    ) -> io::Result<bool> {
        if token != self.packed_snapshot_token() || !self.staged.is_empty() {
            return Ok(false);
        }
        let Some(read_set) = &self.read_set else {
            return Ok(false);
        };
        crate::cancellation::check(self.cancellation.as_ref())?;
        let _snapshot = self.snapshot.read_index()?;
        read_set
            .lock()
            .map_err(|_| io::Error::other("transaction read set poisoned"))?
            .range(Some(after), Some(before))?;
        Ok(true)
    }

    fn validate_against(&self, current: &Inner) -> Result<(), TimedTransactionError> {
        validate(&self.snapshot, &self.read_set, current)
    }

    /// Reads from staged changes first, then from the initial snapshot.
    pub fn get(&self, key: &[u8]) -> io::Result<Option<Vec<u8>>> {
        self.get_admitted(key, |_| Ok(()))
    }

    pub(crate) fn get_admitted(
        &self,
        key: &[u8],
        mut admit: impl FnMut(usize) -> io::Result<()>,
    ) -> io::Result<Option<Vec<u8>>> {
        crate::cancellation::check(self.cancellation.as_ref())?;
        record::validate_key(key)?;
        let snapshot = self.snapshot.read_index()?;
        if let Some(value) = self.staged.get(key) {
            if let Some(value) = value {
                admit(value.len())?;
            }
            return Ok(value.clone());
        }
        if let Some(read_set) = &self.read_set {
            read_set
                .lock()
                .map_err(|_| io::Error::other("transaction read set poisoned"))?
                .point(key)?;
        }
        snapshot
            .index
            .get(key)
            .copied()
            .map(|location| {
                admit(location.length)?;
                snapshot
                    .log
                    .as_ref()
                    .expect("active snapshot retains its log")
                    .read(location)
            })
            .transpose()
    }

    /// Stages a replacement. It is not visible to other readers before commit.
    pub fn put(&mut self, key: &[u8], value: &[u8]) -> io::Result<()> {
        self.stage(Operation::Put, key, value)
    }

    /// Stages a deletion. It is not visible to other readers before commit.
    pub fn delete(&mut self, key: &[u8]) -> io::Result<()> {
        self.stage(Operation::Delete, key, &[])
    }

    /// Scans the initial snapshot merged with this transaction's staged writes.
    /// Bounds are exclusive. Returned pages have the same count and byte limits
    /// as `Store::scan`; continue until empty. Read-set mode validates the
    /// entire requested range, including entries beyond a limited page.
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
        admit: impl FnMut(&[u8], usize) -> bool,
    ) -> io::Result<Vec<Entry>> {
        let mut result = Vec::new();
        self.visit_admitted(after, before, limit, admit, |key, value| {
            result.push((key.to_vec(), value.to_vec()));
            true
        })?;
        Ok(result)
    }

    /// Visits the entries `scan_admitted` would return, in order, lending
    /// each key and verified value instead of copying them. The page ends
    /// when `visit` returns false, as it does when `admit` declines an entry.
    /// `visit` runs while the snapshot is borrowed and must not call back
    /// into this transaction.
    /// Read-set and validation behavior are those of `scan_admitted`.
    pub(crate) fn visit_admitted(
        &self,
        after: Option<&[u8]>,
        before: Option<&[u8]>,
        limit: usize,
        admit: impl FnMut(&[u8], usize) -> bool,
        visit: impl FnMut(&[u8], &[u8]) -> bool,
    ) -> io::Result<()> {
        let mut scan_buf = Vec::new();
        self.visit_admitted_with_buf(after, before, limit, &mut scan_buf, None, admit, visit)
    }

    #[allow(clippy::too_many_arguments)]
    pub(crate) fn visit_admitted_with_buf(
        &self,
        after: Option<&[u8]>,
        before: Option<&[u8]>,
        limit: usize,
        scan_buf: &mut Vec<u8>,
        last_key_out: Option<&mut Vec<u8>>,
        mut admit: impl FnMut(&[u8], usize) -> bool,
        mut visit: impl FnMut(&[u8], &[u8]) -> bool,
    ) -> io::Result<()> {
        crate::cancellation::check(self.cancellation.as_ref())?;
        for key in [after, before].into_iter().flatten() {
            record::validate_key(key)?;
        }
        if limit == 0 || limit > MAX_SCAN_ENTRIES {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "scan limit must be between 1 and 1024",
            ));
        }
        let snapshot = self.snapshot.read_index()?;
        if matches!((after, before), (Some(a), Some(b)) if a >= b) {
            return Ok(());
        }
        if let Some(read_set) = &self.read_set {
            read_set
                .lock()
                .map_err(|_| io::Error::other("transaction read set poisoned"))?
                .range(after, before)?;
        }
        let bounds = (
            after.map_or(Unbounded, Excluded),
            before.map_or(Unbounded, Excluded),
        );
        let log = snapshot
            .log
            .as_ref()
            .expect("active snapshot retains its log");
        let mut read_ahead = crate::log::LogReadAhead::with_buf(log, std::mem::take(scan_buf));
        let commits = &self.snapshot.borrowed_store().commits;
        let mut count = 0_usize;
        let mut bytes = 0_usize;
        let mut last_key: Option<&[u8]> = None;
        let result: io::Result<()> = (|| {
            if self.staged.is_empty() {
                let mut base = snapshot.index.range::<[u8], _>(bounds);
                while count < limit {
                    if commits.failed() {
                        return Err(uncertain_error());
                    }
                    let Some((key, location)) = base.next() else {
                        break;
                    };
                    let size = key.len() + location.length;
                    if bytes + size > MAX_SCAN_BYTES {
                        break;
                    }
                    if !admit(key, location.length) {
                        break;
                    }
                    let remaining = limit - count - 1;
                    let value = read_ahead.read_slice_with_peek(*location, |push| {
                        for (_, next_loc) in base.clone().take(remaining) {
                            if !push(*next_loc) {
                                break;
                            }
                        }
                    })?;
                    bytes += size;
                    count += 1;
                    last_key = Some(key);
                    if !visit(key, &value) {
                        break;
                    }
                }
                return Ok(());
            }
            let mut base = snapshot.index.range::<[u8], _>(bounds).peekable();
            let mut pending = self.staged.range::<[u8], _>(bounds).peekable();
            while count < limit {
                if commits.failed() {
                    return Err(uncertain_error());
                }
                let choice = match (base.peek(), pending.peek()) {
                    (None, None) => break,
                    (Some(_), None) => std::cmp::Ordering::Less,
                    (None, Some(_)) => std::cmp::Ordering::Greater,
                    (Some((base_key, _)), Some((pending_key, _))) => base_key.cmp(pending_key),
                };
                if choice == std::cmp::Ordering::Less {
                    let (key, location) = base.next().expect("peeked base entry");
                    let size = key.len() + location.length;
                    if bytes + size > MAX_SCAN_BYTES {
                        break;
                    }
                    if !admit(key, location.length) {
                        break;
                    }
                    let remaining = limit - count - 1;
                    let value = read_ahead.read_slice_with_peek(*location, |push| {
                        for (_, next_loc) in base.clone().take(remaining) {
                            if !push(*next_loc) {
                                break;
                            }
                        }
                    })?;
                    bytes += size;
                    count += 1;
                    last_key = Some(key);
                    if !visit(key, &value) {
                        break;
                    }
                } else {
                    if choice == std::cmp::Ordering::Equal {
                        base.next();
                    }
                    let (key, value) = pending.next().expect("peeked staged entry");
                    if let Some(value) = value {
                        let size = key.len() + value.len();
                        if bytes + size > MAX_SCAN_BYTES {
                            break;
                        }
                        if !admit(key, value.len()) {
                            break;
                        }
                        bytes += size;
                        count += 1;
                        last_key = Some(key);
                        if !visit(key, value) {
                            break;
                        }
                    }
                }
            }
            Ok(())
        })();
        *scan_buf = read_ahead.into_buf();
        if let (Some(out), Some(key)) = (last_key_out, last_key) {
            out.clear();
            out.extend_from_slice(key);
        }
        result
    }

    /// Counts live keys in the exclusive range, merging staged writes, and
    /// stops once more than `max` are found. It records the same read-set
    /// range dependency as a scan, so a later write into the range conflicts
    /// as it would for a scan, but reads no values: no value checksum is
    /// checked because none is returned. `admit` is called for every counted
    /// key and can stop the count by returning `false`.
    pub(crate) fn count_keys(
        &self,
        after: Option<&[u8]>,
        before: Option<&[u8]>,
        max: usize,
        mut admit: impl FnMut(&[u8]) -> bool,
    ) -> io::Result<usize> {
        crate::cancellation::check(self.cancellation.as_ref())?;
        for key in [after, before].into_iter().flatten() {
            record::validate_key(key)?;
        }
        let snapshot = self.snapshot.read_index()?;
        if matches!((after, before), (Some(a), Some(b)) if a >= b) {
            return Ok(0);
        }
        if let Some(read_set) = &self.read_set {
            read_set
                .lock()
                .map_err(|_| io::Error::other("transaction read set poisoned"))?
                .range(after, before)?;
        }
        if self.snapshot.borrowed_store().commits.failed() {
            return Err(uncertain_error());
        }
        let bounds = (
            after.map_or(Unbounded, Excluded),
            before.map_or(Unbounded, Excluded),
        );
        let mut base = snapshot.index.range::<[u8], _>(bounds).peekable();
        let mut pending = self.staged.range::<[u8], _>(bounds).peekable();
        let mut count = 0_usize;
        loop {
            let choice = match (base.peek(), pending.peek()) {
                (None, None) => break,
                (Some(_), None) => std::cmp::Ordering::Less,
                (None, Some(_)) => std::cmp::Ordering::Greater,
                (Some((base_key, _)), Some((pending_key, _))) => base_key.cmp(pending_key),
            };
            let live_key = if choice == std::cmp::Ordering::Less {
                Some(base.next().expect("peeked base entry").0)
            } else {
                if choice == std::cmp::Ordering::Equal {
                    base.next();
                }
                let (key, value) = pending.next().expect("peeked staged entry");
                value.as_ref().map(|_| key)
            };
            if let Some(key) = live_key {
                if count == max || !admit(key) {
                    return Ok(count + 1);
                }
                count += 1;
            }
        }
        Ok(count)
    }

    /// Visits a single key's verified value bytes with the same admission,
    /// staged-overlay, read-set, and checksum semantics as `get_admitted`,
    /// reusing a bounded thread-local scratch buffer instead of allocating.
    pub(crate) fn visit_point_admitted<R>(
        &self,
        key: &[u8],
        mut admit: impl FnMut(usize) -> io::Result<()>,
        visit: impl FnOnce(&[u8]) -> io::Result<R>,
    ) -> io::Result<Option<R>> {
        crate::cancellation::check(self.cancellation.as_ref())?;
        record::validate_key(key)?;
        let snapshot = self.snapshot.read_index()?;
        if !self.staged.is_empty() {
            if let Some(value) = self.staged.get(key) {
                if let Some(value) = value {
                    admit(value.len())?;
                    return visit(value).map(Some);
                }
                return Ok(None);
            }
        }
        if let Some(read_set) = &self.read_set {
            read_set
                .lock()
                .map_err(|_| io::Error::other("transaction read set poisoned"))?
                .point(key)?;
        }
        let Some(&location) = snapshot.index.get(key) else {
            return Ok(None);
        };
        admit(location.length)?;
        let log = snapshot
            .log
            .as_ref()
            .expect("active snapshot retains its log");
        read_location_borrowed(log, location, visit).map(Some)
    }

    pub(crate) fn with_point_session<T>(
        &self,
        action: impl FnOnce(&mut OrdinaryPointSession<'_>) -> io::Result<T>,
    ) -> io::Result<T> {
        crate::cancellation::check(self.cancellation.as_ref())?;
        let snapshot = self.snapshot.read_index()?;
        let read_set = self
            .read_set
            .as_ref()
            .map(|read_set| {
                read_set
                    .lock()
                    .map_err(|_| io::Error::other("transaction read set poisoned"))
            })
            .transpose()?;
        let log = snapshot
            .log
            .as_ref()
            .expect("active snapshot retains its log");
        let mut session = OrdinaryPointSession {
            tx: self,
            snapshot_index: &snapshot.index,
            deadline: snapshot.deadline,
            log,
            read_ahead: crate::log::LogReadAhead::new(log),
            unique_read_ahead: crate::log::LogReadAhead::new(log),
            used_read_ahead: false,
            used_unique_read_ahead: false,
            read_set,
            cursor: None,
            peek_buf: Vec::new(),
            peek_entries: Vec::new(),
            peek_head: 0,
        };
        action(&mut session)
    }

    fn stage(&mut self, operation: Operation, key: &[u8], value: &[u8]) -> io::Result<()> {
        crate::cancellation::check(self.cancellation.as_ref())?;
        record::validate(operation, key, value)?;
        self.snapshot.ensure_healthy()?;
        let previous = self.staged.get(key);
        if previous.is_none() && self.staged.len() >= MAX_ATOMIC_BATCH_OPERATIONS {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "transaction write count limit exceeded",
            ));
        }
        let old_size = previous.map_or(0, |old| {
            record::HEADER_SIZE
                + key.len()
                + old.as_ref().map_or(0, Vec::len)
                + record::CHECKSUM_SIZE
        });
        let new_size = record::HEADER_SIZE + key.len() + value.len() + record::CHECKSUM_SIZE;
        let total = self.encoded_bytes - old_size + new_size;
        if total > MAX_ATOMIC_BATCH_BYTES {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "transaction encoded write limit exceeded",
            ));
        }
        let increase = new_size.saturating_sub(old_size);
        let decrease = old_size.saturating_sub(new_size);
        let mut reservation = PendingReservation::acquire(
            &self.snapshot.borrowed_store().transaction_budget,
            increase,
        )?;
        let replacement = if operation == Operation::Put {
            Some(value.to_vec())
        } else {
            None
        };
        self.staged.insert(key.to_vec(), replacement);
        if decrease > 0 {
            self.snapshot
                .borrowed_store()
                .transaction_budget
                .lock()
                .unwrap_or_else(|poison| poison.into_inner())
                .release(decrease);
        }
        self.encoded_bytes = total;
        reservation.finish();
        Ok(())
    }
}

const POINT_SCRATCH_MAX_BYTES: usize = 8192;

enum PointScratchSlot {
    Uninit,
    Idle(Vec<u8>),
    InUse,
}

thread_local! {
    static POINT_READ_SCRATCH: std::cell::RefCell<PointScratchSlot> =
        const { std::cell::RefCell::new(PointScratchSlot::Uninit) };
}

struct PointScratchGuard(Vec<u8>);

impl Drop for PointScratchGuard {
    fn drop(&mut self) {
        let buf = std::mem::take(&mut self.0);
        let next = if buf.capacity() <= POINT_SCRATCH_MAX_BYTES {
            PointScratchSlot::Idle(buf)
        } else {
            PointScratchSlot::Uninit
        };
        let _ = POINT_READ_SCRATCH.try_with(|slot| {
            if let Ok(mut guard) = slot.try_borrow_mut() {
                *guard = next;
            }
        });
    }
}

fn read_location_borrowed<R>(
    log: &crate::log::Log,
    location: ValueLocation,
    visit: impl FnOnce(&[u8]) -> io::Result<R>,
) -> io::Result<R> {
    if location.length == 0 {
        log.read_into(location, &mut [])?;
        return visit(&[]);
    }
    if location.length <= POINT_SCRATCH_MAX_BYTES {
        let acquired = POINT_READ_SCRATCH
            .try_with(|slot| {
                let mut guard = slot.try_borrow_mut().ok()?;
                match std::mem::replace(&mut *guard, PointScratchSlot::InUse) {
                    PointScratchSlot::Idle(buf) => Some(buf),
                    PointScratchSlot::Uninit => Some(vec![0_u8; location.length.max(512)]),
                    PointScratchSlot::InUse => None,
                }
            })
            .ok()
            .flatten();
        if let Some(mut buf) = acquired {
            if buf.len() < location.length {
                buf.resize(location.length, 0);
            }
            let mut guard = PointScratchGuard(buf);
            log.read_into(location, &mut guard.0[..location.length])?;
            return visit(&guard.0[..location.length]);
        }
        if location.length <= 128 {
            let mut stack_buf = [0_u8; 128];
            log.read_into(location, &mut stack_buf[..location.length])?;
            return visit(&stack_buf[..location.length]);
        }
    }
    let bytes = log.read(location)?;
    visit(&bytes)
}

pub(crate) struct OrdinaryPointSession<'a> {
    tx: &'a Transaction<'a>,
    snapshot_index: &'a BTreeMap<Vec<u8>, ValueLocation>,
    deadline: Option<Instant>,
    log: &'a crate::log::Log,
    read_ahead: crate::log::LogReadAhead<'a>,
    unique_read_ahead: crate::log::LogReadAhead<'a>,
    used_read_ahead: bool,
    used_unique_read_ahead: bool,
    read_set: Option<std::sync::MutexGuard<'a, super::read_set::ReadSet>>,
    cursor:
        Option<std::iter::Peekable<std::collections::btree_map::Range<'a, Vec<u8>, ValueLocation>>>,
    peek_buf: Vec<u8>,
    peek_entries: Vec<(usize, usize, Option<ValueLocation>)>,
    peek_head: usize,
}

type OrdinaryCursor<'a> =
    std::iter::Peekable<std::collections::btree_map::Range<'a, Vec<u8>, ValueLocation>>;

#[inline]
fn lookup_with_cursor<'a>(
    index: &'a BTreeMap<Vec<u8>, ValueLocation>,
    cursor: &mut Option<OrdinaryCursor<'a>>,
    key: &[u8],
) -> (Option<ValueLocation>, bool) {
    if let Some(iter) = cursor.as_mut() {
        for _ in 0..4 {
            match iter.peek() {
                Some(&(cur_key, &loc)) => match cur_key.as_slice().cmp(key) {
                    std::cmp::Ordering::Equal => {
                        let _ = iter.next();
                        return (Some(loc), true);
                    }
                    std::cmp::Ordering::Less => {
                        let _ = iter.next();
                    }
                    std::cmp::Ordering::Greater => break,
                },
                None => break,
            }
        }
    }
    let mut iter = index
        .range::<[u8], _>((std::ops::Bound::Included(key), Unbounded))
        .peekable();
    let found = match iter.peek() {
        Some(&(cur_key, &loc)) if cur_key.as_slice() == key => {
            let _ = iter.next();
            Some(loc)
        }
        _ => None,
    };
    *cursor = Some(iter);
    (found, false)
}

#[allow(clippy::too_many_arguments, clippy::type_complexity)]
fn visit_ordinary_sub_read(
    tx: &Transaction<'_>,
    snapshot_index: &BTreeMap<Vec<u8>, ValueLocation>,
    deadline: Option<Instant>,
    log: &crate::log::Log,
    read_ahead: &mut crate::log::LogReadAhead<'_>,
    used_read_ahead: &mut bool,
    read_set: &mut Option<std::sync::MutexGuard<'_, super::read_set::ReadSet>>,
    key: &[u8],
    has_upcoming: bool,
    admit: &mut dyn FnMut(usize) -> io::Result<()>,
    peek_keys: &mut dyn FnMut(&mut dyn FnMut(&[u8]) -> bool),
    visit: &mut dyn FnMut(&[u8]) -> io::Result<()>,
) -> io::Result<bool> {
    crate::cancellation::check(tx.cancellation.as_ref())?;
    record::validate_key(key)?;
    if deadline.is_some_and(|deadline| Instant::now() >= deadline) {
        return Err(io::Error::new(io::ErrorKind::TimedOut, "snapshot expired"));
    }
    if tx.snapshot.borrowed_store().commits.failed() {
        return Err(uncertain_error());
    }
    if !tx.staged.is_empty() {
        if let Some(value) = tx.staged.get(key) {
            if let Some(value) = value {
                admit(value.len())?;
                visit(value)?;
                return Ok(true);
            }
            return Ok(false);
        }
    }
    if let Some(read_set) = read_set.as_mut() {
        read_set.point(key)?;
    }
    let Some(&location) = snapshot_index.get(key) else {
        return Ok(false);
    };
    admit(location.length)?;
    if !has_upcoming && !*used_read_ahead && location.length <= POINT_SCRATCH_MAX_BYTES {
        read_location_borrowed(log, location, visit)?;
        return Ok(true);
    }
    *used_read_ahead = true;
    let value = read_ahead.read_slice_with_peek(location, |push| {
        peek_keys(&mut |next_key| {
            if !tx.staged.is_empty() && tx.staged.contains_key(next_key) {
                return true;
            }
            if let Some(&next_loc) = snapshot_index.get(next_key) {
                push(next_loc)
            } else {
                true
            }
        });
    })?;
    visit(&value)?;
    Ok(true)
}

impl OrdinaryPointSession<'_> {
    pub(crate) fn get_admitted_with_peek(
        &mut self,
        key: &[u8],
        mut admit: impl FnMut(usize) -> io::Result<()>,
        peek_keys: impl FnOnce(&mut dyn FnMut(&[u8]) -> bool),
    ) -> io::Result<Option<Vec<u8>>> {
        crate::cancellation::check(self.tx.cancellation.as_ref())?;
        record::validate_key(key)?;
        if self
            .deadline
            .is_some_and(|deadline| Instant::now() >= deadline)
        {
            return Err(io::Error::new(io::ErrorKind::TimedOut, "snapshot expired"));
        }
        if self.tx.snapshot.borrowed_store().commits.failed() {
            return Err(uncertain_error());
        }
        if let Some(value) = self.tx.staged.get(key) {
            if let Some(value) = value {
                admit(value.len())?;
            }
            return Ok(value.clone());
        }
        if let Some(read_set) = &mut self.read_set {
            read_set.point(key)?;
        }
        let Some(&location) = self.snapshot_index.get(key) else {
            return Ok(None);
        };
        admit(location.length)?;
        let value = self.read_ahead.read_with_peek(location, |push| {
            peek_keys(&mut |next_key| {
                if self.tx.staged.contains_key(next_key) {
                    return true;
                }
                if let Some(&next_loc) = self.snapshot_index.get(next_key) {
                    push(next_loc)
                } else {
                    true
                }
            });
        })?;
        Ok(Some(value))
    }

    /// Reads `key` with the same admission, read-set, checksum, and read-ahead
    /// semantics as `get_admitted_with_peek`, lending the verified value bytes
    /// without copying and reusing sequential B-tree cursor and peeked
    /// locations across consecutive lookups.
    #[allow(clippy::type_complexity)]
    pub(crate) fn visit_admitted_with_peek<R>(
        &mut self,
        key: &[u8],
        has_upcoming: bool,
        mut admit: impl FnMut(usize) -> io::Result<()>,
        peek_keys: impl FnOnce(&mut dyn FnMut(&[u8]) -> bool),
        visit: impl FnOnce(
            &[u8],
            &mut dyn FnMut(
                &[u8],
                bool,
                &mut dyn FnMut(usize) -> io::Result<()>,
                &mut dyn FnMut(&mut dyn FnMut(&[u8]) -> bool),
                &mut dyn FnMut(&[u8]) -> io::Result<()>,
            ) -> io::Result<bool>,
        ) -> io::Result<R>,
    ) -> io::Result<Option<R>> {
        let Self {
            tx,
            snapshot_index,
            deadline,
            log,
            read_ahead,
            unique_read_ahead,
            used_read_ahead,
            used_unique_read_ahead,
            read_set,
            cursor,
            peek_buf,
            peek_entries,
            peek_head,
        } = self;
        crate::cancellation::check(tx.cancellation.as_ref())?;
        record::validate_key(key)?;
        if deadline.is_some_and(|deadline| Instant::now() >= deadline) {
            return Err(io::Error::new(io::ErrorKind::TimedOut, "snapshot expired"));
        }
        if tx.snapshot.borrowed_store().commits.failed() {
            return Err(uncertain_error());
        }
        if !tx.staged.is_empty() {
            if let Some(value) = tx.staged.get(key) {
                if let Some(value) = value {
                    admit(value.len())?;
                    let mut sub_read =
                        |sub_key: &[u8],
                         sub_upcoming: bool,
                         sub_admit: &mut dyn FnMut(usize) -> io::Result<()>,
                         sub_peek: &mut dyn FnMut(&mut dyn FnMut(&[u8]) -> bool),
                         sub_visit: &mut dyn FnMut(&[u8]) -> io::Result<()>| {
                            visit_ordinary_sub_read(
                                tx,
                                snapshot_index,
                                *deadline,
                                log,
                                unique_read_ahead,
                                used_unique_read_ahead,
                                read_set,
                                sub_key,
                                sub_upcoming,
                                sub_admit,
                                sub_peek,
                                sub_visit,
                            )
                        };
                    return visit(value, &mut sub_read).map(Some);
                }
                return Ok(None);
            }
        }
        if let Some(read_set) = read_set.as_mut() {
            read_set.point(key)?;
        }
        let location = if *peek_head < peek_entries.len()
            && &peek_buf[peek_entries[*peek_head].0..peek_entries[*peek_head].1] == key
        {
            let loc = peek_entries[*peek_head].2;
            *peek_head += 1;
            loc
        } else if !has_upcoming && cursor.is_none() {
            snapshot_index.get(key).copied()
        } else {
            lookup_with_cursor(snapshot_index, cursor, key).0
        };
        let Some(location) = location else {
            return Ok(None);
        };
        admit(location.length)?;
        if !has_upcoming && !*used_read_ahead && location.length <= POINT_SCRATCH_MAX_BYTES {
            let mut sub_read =
                |sub_key: &[u8],
                 sub_upcoming: bool,
                 sub_admit: &mut dyn FnMut(usize) -> io::Result<()>,
                 sub_peek: &mut dyn FnMut(&mut dyn FnMut(&[u8]) -> bool),
                 sub_visit: &mut dyn FnMut(&[u8]) -> io::Result<()>| {
                    visit_ordinary_sub_read(
                        tx,
                        snapshot_index,
                        *deadline,
                        log,
                        unique_read_ahead,
                        used_unique_read_ahead,
                        read_set,
                        sub_key,
                        sub_upcoming,
                        sub_admit,
                        sub_peek,
                        sub_visit,
                    )
                };
            return read_location_borrowed(log, location, |bytes| visit(bytes, &mut sub_read))
                .map(Some);
        }
        *used_read_ahead = true;
        let value = read_ahead.read_slice_with_peek(location, |push| {
            peek_buf.clear();
            peek_entries.clear();
            *peek_head = 0;
            let mut peek_cursor = cursor.clone();
            let mut peek_diverged = false;
            peek_keys(&mut |next_key| {
                if !tx.staged.is_empty() && tx.staged.contains_key(next_key) {
                    return true;
                }
                let (next_loc, hit_cursor) =
                    lookup_with_cursor(snapshot_index, &mut peek_cursor, next_key);
                if !hit_cursor {
                    peek_diverged = true;
                }
                if peek_diverged {
                    let start = peek_buf.len();
                    peek_buf.extend_from_slice(next_key);
                    peek_entries.push((start, peek_buf.len(), next_loc));
                }
                if let Some(next_loc) = next_loc {
                    push(next_loc)
                } else {
                    true
                }
            });
        })?;
        let mut sub_read =
            |sub_key: &[u8],
             sub_upcoming: bool,
             sub_admit: &mut dyn FnMut(usize) -> io::Result<()>,
             sub_peek: &mut dyn FnMut(&mut dyn FnMut(&[u8]) -> bool),
             sub_visit: &mut dyn FnMut(&[u8]) -> io::Result<()>| {
                visit_ordinary_sub_read(
                    tx,
                    snapshot_index,
                    *deadline,
                    log,
                    unique_read_ahead,
                    used_unique_read_ahead,
                    read_set,
                    sub_key,
                    sub_upcoming,
                    sub_admit,
                    sub_peek,
                    sub_visit,
                )
            };
        visit(&value, &mut sub_read).map(Some)
    }
}

impl Store {
    /// Returns this open store's logical transaction reservation usage.
    pub fn transaction_budget_status(&self) -> io::Result<crate::TransactionBudgetStatus> {
        Ok(self
            .transaction_budget
            .lock()
            .map_err(|_| io::Error::other("transaction budget poisoned"))?
            .status())
    }

    /// Sets the aggregate staged-record reservation limit for this open store.
    /// Values above the hard maximum are invalid. Lowering the limit below
    /// current reservations returns `WouldBlock` without changing it. Zero is
    /// allowed and prevents nonempty transaction staging. This does not limit
    /// ordinary writes, snapshots, allocator overhead or total process memory.
    /// The limit is process-local and resets when the store is reopened.
    pub fn set_transaction_staging_limit(&self, limit: usize) -> io::Result<()> {
        self.transaction_budget
            .lock()
            .map_err(|_| io::Error::other("transaction budget poisoned"))?
            .set_limit(limit)
    }

    /// Sets the process-local active transaction limit for this open store.
    /// Admissions include queued calls, callbacks and commits. Reducing the
    /// limit below the active count returns `WouldBlock`; zero rejects all new
    /// transactions. Independent writes and snapshots are unaffected. This is
    /// not a total-memory or cross-store limit, and resets on reopen.
    pub fn set_active_transaction_limit(&self, limit: usize) -> io::Result<()> {
        self.transaction_budget
            .lock()
            .map_err(|_| io::Error::other("transaction budget poisoned"))?
            .set_active_limit(limit)
    }

    /// Runs an optimistic serializable point transaction on this store.
    ///
    /// The callback runs without holding the writer barrier, on a bounded
    /// initial snapshot. If *any* other mutation publishes before validation,
    /// this call returns `WouldBlock` without writing the staged changes. The
    /// caller may retry a confirmed conflict, but the callback is never
    /// automatically rerun. Use [`crate::is_transaction_conflict`] on the
    /// directly returned error: `WouldBlock` alone can also be an uncertain
    /// commit I/O error. A
    /// callback error/panic discards staged changes; external side effects are
    /// not rolled back. Use the transaction's methods for transactional reads.
    ///
    /// Commit uses one atomic DB02 batch and requires a witnessed V2/V3 store.
    /// A commit I/O error has an unknown outcome. Read-only callbacks do not
    /// create a log record. The initial snapshot currently requires the store
    /// to fit the public per-snapshot limits; aggregate snapshot limits apply.
    /// Across transactions on one store, encoded staged records also share
    /// `MAX_TRANSACTION_STAGED_TOTAL_BYTES`; rejection happens before staging.
    /// This logical byte budget is not a total process-memory limit.
    pub fn transaction<T>(
        &self,
        action: impl FnOnce(&mut Transaction<'_>) -> io::Result<T>,
    ) -> io::Result<T> {
        self.run_transaction(action, None, false, None, None, None)
            .map_err(TimedTransactionError::into_io)
    }

    /// Runs a serializable transaction validating its point and range reads.
    ///
    /// Unrelated intervening writes do not force a conflict. The validator
    /// compares immutable record locations and the complete requested ranges
    /// against a stable published index. An absent key inserted and deleted before
    /// validation may return to the same state without a conflict. Callbacks
    /// are not retried and external side effects are not rolled back.
    /// Read dependencies have per-transaction count and byte limits.
    pub fn transaction_with_read_set<T>(
        &self,
        action: impl FnOnce(&mut Transaction<'_>) -> io::Result<T>,
    ) -> io::Result<T> {
        self.run_transaction(
            action,
            Some(super::read_set::ReadSet::default()),
            false,
            None,
            None,
            None,
        )
        .map_err(TimedTransactionError::into_io)
    }

    /// Runs a read-set transaction with FIFO admission among calls to this method.
    ///
    /// The callback completes before admission. Other store operations and
    /// non-FIFO transactions do not enter this queue, and scheduling or I/O can
    /// delay a turn without bound. FIFO can increase median latency and retries;
    /// measure it for the actual workload. Isolation and commit rules are the
    /// same as `transaction_with_read_set`.
    pub fn transaction_with_read_set_fifo<T>(
        &self,
        action: impl FnOnce(&mut Transaction<'_>) -> io::Result<T>,
    ) -> io::Result<T> {
        self.run_transaction(
            action,
            Some(super::read_set::ReadSet::default()),
            true,
            None,
            None,
            None,
        )
        .map_err(TimedTransactionError::into_io)
    }

    /// Runs a transaction with a monotonic, operation-boundary deadline.
    ///
    /// `DeadlineExceeded` means this transaction's staged changes were not
    /// submitted for commit. A callback or commit can instead return an
    /// `Operation` error, including an I/O timeout with an unknown outcome.
    /// Callback side effects and independent store operations are not rolled
    /// back. A callback that forwards an expired snapshot read returns that
    /// read error as `Operation`, not `DeadlineExceeded`.
    ///
    /// FIFO admission and the pre-commit writer barrier observe expiry while
    /// waiting. Callback work, other lock waits and I/O are not forcibly
    /// interrupted; this is not a bounded-completion guarantee. After commit
    /// starts, synchronization runs to completion and can return success after
    /// the deadline; an I/O failure must retain its unknown-outcome semantics.
    pub fn transaction_until<T>(
        &self,
        deadline: Instant,
        mode: TransactionMode,
        action: impl FnOnce(&mut Transaction<'_>) -> io::Result<T>,
    ) -> Result<T, TimedTransactionError> {
        let (track_reads, fifo) = match mode {
            TransactionMode::Conservative => (false, false),
            TransactionMode::ReadSet => (true, false),
            TransactionMode::ReadSetFifo => (true, true),
        };
        self.run_transaction(
            action,
            track_reads.then(super::read_set::ReadSet::default),
            fifo,
            Some(deadline),
            None,
            None,
        )
    }

    /// Runs a transaction with cooperative cancellation and an optional
    /// monotonic deadline. `Cancelled` or `DeadlineExceeded` means staged
    /// writes were not submitted for commit. Cancellation is checked at
    /// operation boundaries and while waiting for FIFO admission or the
    /// pre-commit writer barrier. Callbacks, other lock waits and I/O are not
    /// forcibly interrupted; completion time is not bounded. Once commit
    /// begins, it may succeed after cancellation or return an operation error
    /// with an unknown outcome. Callback side effects are not rolled back.
    pub fn transaction_controlled<T>(
        &self,
        cancellation: &crate::CancellationToken,
        deadline: Option<Instant>,
        mode: TransactionMode,
        action: impl FnOnce(&mut Transaction<'_>) -> io::Result<T>,
    ) -> Result<T, crate::ControlledTransactionError> {
        let (track_reads, fifo) = match mode {
            TransactionMode::Conservative => (false, false),
            TransactionMode::ReadSet => (true, false),
            TransactionMode::ReadSetFifo => (true, true),
        };
        self.run_transaction(
            action,
            track_reads.then(super::read_set::ReadSet::default),
            fifo,
            deadline,
            Some(cancellation),
            None,
        )
        .map_err(crate::cancellation::classify)
    }

    /// Runs a transaction with optional controls and structured failure outcomes.
    ///
    /// Rejection, callback failure, cancellation and expiry guarantee only
    /// that this transaction's staged writes were not submitted. Callback
    /// side effects and independent writes are not rolled back. An unknown
    /// outcome requires reconciliation before retry and can conservatively
    /// include a queued request that failed before append. Recovery may not
    /// identify whether a particular operation took effect.
    /// Existing modes, limits and control timing are unchanged. Panics unwind
    /// instead of returning a structured failure.
    pub fn transaction_detailed<T>(
        &self,
        mode: TransactionMode,
        deadline: Option<Instant>,
        cancellation: Option<&crate::CancellationToken>,
        action: impl FnOnce(&mut Transaction<'_>) -> io::Result<T>,
    ) -> Result<T, crate::TransactionFailure> {
        self.transaction_detailed_with_validation_limit(mode, deadline, cancellation, None, action)
    }

    pub(crate) fn transaction_detailed_with_validation_limit<T>(
        &self,
        mode: TransactionMode,
        deadline: Option<Instant>,
        cancellation: Option<&crate::CancellationToken>,
        validation_limit: Option<u64>,
        action: impl FnOnce(&mut Transaction<'_>) -> io::Result<T>,
    ) -> Result<T, crate::TransactionFailure> {
        let (track_reads, fifo) = match mode {
            TransactionMode::Conservative => (false, false),
            TransactionMode::ReadSet => (true, false),
            TransactionMode::ReadSetFifo => (true, true),
        };
        let tracker = crate::transaction_outcome::Tracker::new();
        self.run_transaction(
            action,
            track_reads.then(|| super::read_set::ReadSet::with_validation_limit(validation_limit)),
            fifo,
            deadline,
            cancellation,
            Some(&tracker),
        )
        .map_err(|error| tracker.classify(error))
    }

    fn run_transaction<T>(
        &self,
        action: impl FnOnce(&mut Transaction<'_>) -> io::Result<T>,
        read_set: Option<super::read_set::ReadSet>,
        fifo: bool,
        deadline: Option<Instant>,
        cancellation: Option<&crate::CancellationToken>,
        tracker: Option<&crate::transaction_outcome::Tracker>,
    ) -> Result<T, TimedTransactionError> {
        check_deadline(deadline)?;
        crate::cancellation::check(cancellation)?;
        let _admission =
            crate::transaction_budget::ActiveTransaction::acquire(&self.transaction_budget)?;
        let snapshot = self.transaction_snapshot(deadline).map_err(|error| {
            if deadline.is_some() && error.kind() == io::ErrorKind::TimedOut {
                TimedTransactionError::DeadlineExceeded
            } else {
                TimedTransactionError::Operation(error)
            }
        })?;
        crate::cancellation::check(cancellation)?;
        let mut txn = Transaction {
            snapshot,
            staged: BTreeMap::new(),
            encoded_bytes: 4,
            read_set: read_set.map(Mutex::new),
            cancellation: cancellation.cloned(),
        };
        if let Some(tracker) = tracker {
            tracker.callback();
        }
        let result = action(&mut txn)?;
        if let Some(tracker) = tracker {
            tracker.before_commit();
        }
        check_deadline(deadline)?;
        crate::cancellation::check(cancellation)?;
        // Opt-in FIFO admission does not replace the writer barrier protecting
        // validation, publication and synchronization.
        let _turn = if fifo {
            Some(if cancellation.is_some() {
                self.transaction_queue
                    .enter_controlled(deadline, cancellation)
                    .map_err(|error| {
                        if error.kind() == io::ErrorKind::TimedOut {
                            TimedTransactionError::DeadlineExceeded
                        } else {
                            TimedTransactionError::Operation(error)
                        }
                    })?
            } else if deadline.is_some() {
                self.transaction_queue
                    .enter_until(deadline)
                    .map_err(|error| {
                        if error.kind() == io::ErrorKind::TimedOut {
                            TimedTransactionError::DeadlineExceeded
                        } else {
                            TimedTransactionError::Operation(error)
                        }
                    })?
            } else {
                self.transaction_queue.enter()?
            })
        } else {
            None
        };
        if !txn.staged.is_empty() {
            return self
                .commit_pipelined(txn, deadline, cancellation, tracker)
                .map(|()| result);
        }
        // A stable published index is sufficient to serialize a
        // read-only transaction. A concurrent append has not published
        // yet and cannot change this index while the guard is held.
        match self.inner.try_read() {
            Ok(current) => {
                check_deadline(deadline)?;
                crate::cancellation::check(cancellation)?;
                self.check_read_only_validation()?;
                txn.validate_against(&current)?;
                check_deadline(deadline)?;
                crate::cancellation::check(cancellation)?;
                self.check_read_only_validation()?;
                drop(current);
                txn.snapshot.cancel();
                return Ok(result);
            }
            Err(std::sync::TryLockError::Poisoned(_)) => {
                return Err(io::Error::other("store lock poisoned").into());
            }
            // Keep the existing cancellation-aware wait when index
            // publication is already holding the exclusive index lock.
            Err(std::sync::TryLockError::WouldBlock) => {}
        }
        let _writer =
            crate::cancellation::write_lock(&self.writes, deadline, cancellation, || {
                io::Error::other("write barrier poisoned")
            })?;
        check_deadline(deadline)?;
        crate::cancellation::check(cancellation)?;
        if self.commits.failed() {
            return Err(uncertain_error().into());
        }
        {
            let current = self.read()?;
            txn.validate_against(&current)?;
        }
        txn.snapshot.cancel();
        check_deadline(deadline)?;
        crate::cancellation::check(cancellation)?;
        Ok(result)
    }

    // Commits a writing transaction under shared barrier access, so
    // independent transactions and ordinary writes share group commits.
    // Validation runs under the coordinator's queue mutex, immediately
    // before the batch is queued, against both the published index and the
    // keys of every queued but unpublished record. Every record ordered
    // before this one is therefore either published, and checked by the
    // usual validation, or pending, and checked against the observations. A
    // read-set transaction conflicts when a pending write touches an
    // observed point or range; a conservative one conflicts on any pending
    // write. Shared access is held until acknowledgement, so exclusive
    // writers and maintenance still see no unacknowledged writes in flight.
    fn commit_pipelined(
        &self,
        mut txn: Transaction<'_>,
        deadline: Option<Instant>,
        cancellation: Option<&crate::CancellationToken>,
        tracker: Option<&crate::transaction_outcome::Tracker>,
    ) -> Result<(), TimedTransactionError> {
        let _writer = crate::cancellation::read_lock(&self.writes, deadline, cancellation, || {
            io::Error::other("write barrier poisoned")
        })?;
        check_deadline(deadline)?;
        crate::cancellation::check(cancellation)?;
        if self.commits.failed() {
            return Err(uncertain_error().into());
        }
        // Disjoint borrows: the batch borrows the staged values while the
        // submission validates against the snapshot and read set.
        let Transaction {
            snapshot,
            staged,
            read_set,
            ..
        } = &mut txn;
        let (staged, read_set) = (&*staged, &*read_set);
        // Deletions first avoid a transient quota overshoot when a
        // transaction atomically replaces one key with another.
        let mut operations = Vec::with_capacity(staged.len());
        for (key, value) in staged.iter() {
            if value.is_none() {
                operations.push(BatchOperation::Delete { key });
            }
        }
        for (key, value) in staged.iter() {
            if let Some(value) = value {
                operations.push(BatchOperation::Put { key, value });
            }
        }
        let batch = BatchLayout::new(&operations)?;
        check_deadline(deadline)?;
        crate::cancellation::check(cancellation)?;
        let touched = |pending: &super::commit::PendingWrites<'_>| -> io::Result<bool> {
            Ok(match read_set {
                Some(read_set) => read_set
                    .lock()
                    .map_err(|_| io::Error::other("transaction read set poisoned"))?
                    .touches(pending),
                None => !pending.is_empty(),
            })
        };
        let mut overlapped = false;
        let submitted = self.write_batch_locked(batch, tracker, |pending| {
            check_deadline(deadline)?;
            crate::cancellation::check(cancellation)?;
            {
                let current = self.read()?;
                validate(snapshot, read_set, &current)?;
            }
            if touched(pending)? {
                overlapped = true;
                return Err(crate::transaction_conflict::conflict(
                    "transaction conflict: a queued write overlaps the observed state",
                )
                .into());
            }
            // Validation can wait for the index lock; recheck the controls
            // before the batch is queued, as the exclusive path does.
            check_deadline(deadline)?;
            crate::cancellation::check(cancellation)?;
            // The private snapshot is no longer observed. Releasing it before
            // the batch is queued avoids pinning the index root, which
            // would make publication copy it.
            snapshot.cancel();
            Ok(())
        });
        if overlapped {
            // Report the conflict only once the overlapping writes are
            // published, so a retry sees them rather than spinning while
            // they synchronize, as it would have waited for the barrier.
            self.commits.wait_while_pending(
                |pending| touched(pending).unwrap_or(false),
                deadline,
                cancellation,
            )?;
        }
        submitted
    }

    fn check_read_only_validation(&self) -> io::Result<()> {
        if self.writes.is_poisoned() {
            return Err(io::Error::other("write barrier poisoned"));
        }
        if self.commits.failed() {
            return Err(uncertain_error());
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::{Arc, mpsc};
    use std::thread;
    use std::time::Duration;

    #[cfg(feature = "packed-sql")]
    #[test]
    fn packed_inspection_releases_the_writer_but_excludes_new_appends() {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::open(dir.path()).unwrap();
        let start = store.log.len().unwrap();
        store.put(b"before", b"one").unwrap();
        store
            .transaction_with_read_set(|tx| {
                tx.inspect_projection_log(|log, end| {
                    let proof = store.writes.try_write_for(Duration::ZERO).unwrap();
                    drop(proof);
                    store.put(b"after", b"two")?;
                    assert!(log.len()? > end);
                    let mut keys = Vec::new();
                    log.visit_synchronized_range(start, end, |key, _| {
                        keys.push(key.into_owned());
                        Ok(())
                    })?;
                    assert_eq!(keys, vec![b"before".to_vec()]);
                    Ok(())
                })?
                .expect("capture the witnessed snapshot");
                assert!(tx.inspect_projection_log(|_, _| Ok(()))?.is_none());
                Ok(())
            })
            .unwrap();
    }

    #[test]
    fn transaction_reads_use_captured_log_with_staging_and_validation() {
        let dir = tempfile::tempdir().unwrap();
        let other_dir = tempfile::tempdir().unwrap();
        let store = Store::open(dir.path()).unwrap();
        let other = Store::open(other_dir.path()).unwrap();
        for (key, original, captured) in [
            (&b"a"[..], &b"old-a"[..], &b"new-a"[..]),
            (b"b", b"old-b", b"new-b"),
            (b"c", b"old-c", b"new-c"),
        ] {
            store.put(key, original).unwrap();
            other.put(key, captured).unwrap();
        }
        // Model a captured handle distinct from Store::log without publishing a
        // live switch. The index must carry the captured records' checksums.
        {
            let mut inner = store.inner.write().unwrap();
            inner.log = Some(Arc::clone(&other.log));
            inner.index = Arc::clone(&other.inner.read().unwrap().index);
        }
        let result = store.transaction_with_read_set(|tx| {
            assert_eq!(tx.get(b"a")?, Some(b"new-a".to_vec()));
            tx.put(b"b", b"staged")?;
            tx.delete(b"c")?;
            tx.put(b"d", b"added")?;
            assert_eq!(tx.get(b"b")?, Some(b"staged".to_vec()));
            assert_eq!(tx.get(b"c")?, None);
            assert_eq!(
                tx.scan(None, None, 10)?,
                vec![
                    (b"a".to_vec(), b"new-a".to_vec()),
                    (b"b".to_vec(), b"staged".to_vec()),
                    (b"d".to_vec(), b"added".to_vec()),
                ]
            );
            store.put(b"a", b"changed")?;
            Ok(())
        });
        let error = result.unwrap_err();
        assert!(crate::is_transaction_conflict(&error), "{error:?}");
        assert_eq!(store.get(b"d").unwrap(), None);
    }

    #[test]
    fn cancelled_transaction_reads_reject_staged_and_captured_values() {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::open(dir.path()).unwrap();
        store.put(b"base", b"value").unwrap();
        let token = crate::CancellationToken::new();
        let result = store.transaction_controlled(&token, None, TransactionMode::ReadSet, |tx| {
            tx.put(b"staged", b"value")?;
            token.cancel();
            assert!(tx.get(b"base").is_err());
            assert!(tx.get(b"staged").is_err());
            assert!(tx.scan(None, None, 10).is_err());
            Ok(())
        });
        assert!(matches!(
            result,
            Err(crate::ControlledTransactionError::Cancelled)
        ));
        assert_eq!(store.get(b"staged").unwrap(), None);
    }

    #[test]
    fn conservative_transaction_rejects_identity_change_without_mutation() {
        let directory = tempfile::tempdir().unwrap();
        let store = Store::open(directory.path()).unwrap();
        for replacement in [None, Some(crate::log::GenerationId([42; 16]))] {
            let original = store.read().unwrap().log_generation;
            let error = store
                .transaction(|tx| {
                    tx.put(b"staged", b"value")?;
                    store.inner.write().unwrap().log_generation = replacement;
                    Ok(())
                })
                .unwrap_err();
            store.inner.write().unwrap().log_generation = original;
            assert!(crate::is_transaction_conflict(&error));
            assert_eq!(store.get(b"staged").unwrap(), None);
        }
    }

    #[test]
    fn deadline_expiring_during_read_set_validation_rejects_staged_writes() {
        let directory = tempfile::tempdir().unwrap();
        let store = Arc::new(Store::open(directory.path()).unwrap());
        store.put(b"observed", b"value").unwrap();
        let (ready_tx, ready_rx) = mpsc::channel();
        let (resume_tx, resume_rx) = mpsc::channel();
        let deadline = Instant::now() + Duration::from_secs(3);
        let worker_store = Arc::clone(&store);
        let worker = thread::spawn(move || {
            worker_store.transaction_until(deadline, TransactionMode::ReadSet, |tx| {
                assert_eq!(tx.get(b"observed")?.as_deref(), Some(&b"value"[..]));
                tx.put(b"staged", b"must-not-commit")?;
                ready_tx.send(()).unwrap();
                resume_rx.recv().unwrap();
                Ok(())
            })
        });
        ready_rx.recv_timeout(Duration::from_secs(2)).unwrap();
        store.put(b"unrelated", b"committed").unwrap();
        let index_lock = store.inner.write().unwrap();
        resume_tx.send(()).unwrap();
        let mut writer_acquired = false;
        while Instant::now() < deadline {
            // A writing transaction holds the barrier, shared, through
            // validation and synchronization.
            if store.writes.try_write_for(Duration::ZERO).is_err() {
                writer_acquired = true;
                break;
            }
            thread::yield_now();
        }
        // Leave time for the worker to reach the index read after taking the
        // writer barrier; the held index lock prevents validation until expiry.
        thread::sleep(deadline.saturating_duration_since(Instant::now()));
        drop(index_lock);
        let result = worker.join().unwrap();
        assert!(
            writer_acquired,
            "worker did not reach the writer barrier before expiry"
        );
        assert!(
            matches!(result, Err(TimedTransactionError::DeadlineExceeded)),
            "{result:?}"
        );
        assert_eq!(store.get(b"staged").unwrap(), None);
        assert_eq!(
            store.get(b"unrelated").unwrap().as_deref(),
            Some(&b"committed"[..])
        );
        drop(store);
        let reopened = crate::test_support::retry_lock(|| Store::open(directory.path())).unwrap();
        assert_eq!(reopened.get(b"staged").unwrap(), None);
        assert_eq!(
            reopened.get(b"unrelated").unwrap().as_deref(),
            Some(&b"committed"[..])
        );
    }

    #[test]
    fn poisoned_transaction_budget_rejects_new_admissions() {
        let directory = tempfile::tempdir().unwrap();
        let store = Store::open(directory.path()).unwrap();
        let panic = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _guard = store.transaction_budget.lock().unwrap();
            panic!("injected transaction budget panic");
        }));
        assert!(panic.is_err());
        let called = std::cell::Cell::new(false);
        let result = store.transaction(|_| {
            called.set(true);
            Ok(())
        });
        assert_eq!(result.unwrap_err().kind(), io::ErrorKind::Other);
        assert!(!called.get());
        assert_eq!(
            store.set_active_transaction_limit(1).unwrap_err().kind(),
            io::ErrorKind::Other
        );
        store.put(b"direct", b"allowed").unwrap();
        assert_eq!(
            store.get(b"direct").unwrap().as_deref(),
            Some(&b"allowed"[..])
        );
        drop(store);
        let recovered = crate::test_support::retry_lock(|| Store::open(directory.path())).unwrap();
        assert_eq!(
            recovered.get(b"direct").unwrap().as_deref(),
            Some(&b"allowed"[..])
        );
        recovered
            .transaction(|tx| tx.put(b"after-reopen", b"ok"))
            .unwrap();
    }

    #[test]
    fn cancellation_removes_a_fifo_waiter_before_the_preceding_turn_ends() {
        let directory = tempfile::tempdir().unwrap();
        let store = Arc::new(Store::open(directory.path()).unwrap());
        store.set_active_transaction_limit(2).unwrap();
        let first = store.transaction_queue.enter().unwrap();
        let token = crate::CancellationToken::new();
        let (done_tx, done_rx) = mpsc::channel();
        let writer = Arc::clone(&store);
        let worker_token = token.clone();
        let worker = thread::spawn(move || {
            let result = writer.transaction_controlled(
                &worker_token,
                None,
                TransactionMode::ReadSetFifo,
                |tx| tx.put(b"key", b"value"),
            );
            done_tx.send(result).unwrap();
        });
        let timeout = Instant::now() + Duration::from_secs(10);
        while store.transaction_queue.queued_for_test() != 2 {
            assert!(Instant::now() < timeout);
            thread::yield_now();
        }
        let follower_store = Arc::clone(&store);
        let follower = thread::spawn(move || {
            follower_store.transaction_with_read_set_fifo(|tx| tx.put(b"later", b"ok"))
        });
        while store.transaction_queue.queued_for_test() != 3 {
            assert!(Instant::now() < timeout);
            thread::yield_now();
        }
        assert_eq!(
            store
                .transaction_budget_status()
                .unwrap()
                .active_transactions,
            2
        );
        assert_eq!(
            store.transaction(|_| Ok(())).unwrap_err().kind(),
            io::ErrorKind::WouldBlock
        );
        token.cancel();
        let early = done_rx.recv_timeout(Duration::from_secs(5));
        if early.is_ok() {
            assert_eq!(
                store
                    .transaction_budget_status()
                    .unwrap()
                    .active_transactions,
                1
            );
        }
        drop(first);
        let early_result = early.is_ok();
        let result =
            early.unwrap_or_else(|_| done_rx.recv_timeout(Duration::from_secs(5)).unwrap());
        worker.join().unwrap();
        follower.join().unwrap().unwrap();
        assert!(
            early_result,
            "cancelled FIFO admission did not finish until the prior turn ended"
        );
        assert!(matches!(
            result,
            Err(crate::ControlledTransactionError::Cancelled)
        ));
        assert_eq!(store.transaction_queue.queued_for_test(), 0);
        assert_eq!(
            store
                .transaction_budget_status()
                .unwrap()
                .active_transactions,
            0
        );
        assert_eq!(store.get(b"key").unwrap(), None);
        assert_eq!(store.get(b"later").unwrap().as_deref(), Some(&b"ok"[..]));
    }

    #[test]
    fn cancellation_after_staging_with_writer_lock_held_aborts_before_append() {
        let directory = tempfile::tempdir().unwrap();
        let store = Arc::new(Store::open(directory.path()).unwrap());
        let writer_guard = store.writes.write().unwrap();
        let token = crate::CancellationToken::new();
        let (staged_tx, staged_rx) = mpsc::channel();
        let (done_tx, done_rx) = mpsc::channel();
        let writer = Arc::clone(&store);
        let worker_token = token.clone();
        let worker = thread::spawn(move || {
            let result = writer.transaction_controlled(
                &worker_token,
                None,
                TransactionMode::Conservative,
                |tx| {
                    tx.put(b"key", b"value")?;
                    staged_tx.send(()).map_err(io::Error::other)
                },
            );
            done_tx.send(result).unwrap();
        });
        staged_rx.recv_timeout(Duration::from_secs(10)).unwrap();
        token.cancel();
        let early = done_rx.recv_timeout(Duration::from_secs(3));
        drop(writer_guard);
        let returned_while_locked = early.is_ok();
        let result =
            early.unwrap_or_else(|_| done_rx.recv_timeout(Duration::from_secs(5)).unwrap());
        worker.join().unwrap();
        assert!(
            returned_while_locked,
            "cancellation waited for the writer lock"
        );
        assert!(matches!(
            result,
            Err(crate::ControlledTransactionError::Cancelled)
        ));
        assert_eq!(store.get(b"key").unwrap(), None);
        assert_eq!(store.transaction_budget.lock().unwrap().used, 0);
    }

    #[test]
    fn cancelled_fifo_turn_releases_waiting_follower_before_writer_unlocks() {
        let directory = tempfile::tempdir().unwrap();
        let store = Arc::new(Store::open(directory.path()).unwrap());
        let held = store.writes.write().unwrap();
        let token = crate::CancellationToken::new();
        let worker_token = token.clone();
        let first_store = Arc::clone(&store);
        let (staged_tx, staged_rx) = mpsc::channel();
        let (done_tx, done_rx) = mpsc::channel();
        let first = thread::spawn(move || {
            let result = first_store.transaction_controlled(
                &worker_token,
                None,
                TransactionMode::ReadSetFifo,
                |tx| {
                    tx.put(b"aborted", b"value")?;
                    staged_tx.send(()).map_err(io::Error::other)
                },
            );
            done_tx.send(result).unwrap();
        });
        staged_rx.recv_timeout(Duration::from_secs(10)).unwrap();
        let follower_store = Arc::clone(&store);
        let follower = thread::spawn(move || {
            follower_store.transaction_with_read_set_fifo(|tx| tx.put(b"follower", b"ok"))
        });
        let timeout = Instant::now() + Duration::from_secs(10);
        while store.transaction_queue.queued_for_test() != 2 {
            assert!(Instant::now() < timeout);
            thread::yield_now();
        }
        token.cancel();
        let early = done_rx.recv_timeout(Duration::from_secs(5));
        drop(held);
        let result = early.expect("cancelled turn remained blocked on writer lock");
        assert!(matches!(
            result,
            Err(crate::ControlledTransactionError::Cancelled)
        ));
        first.join().unwrap();
        follower.join().unwrap().unwrap();
        assert_eq!(store.transaction_queue.queued_for_test(), 0);
        assert_eq!(
            store
                .transaction_budget_status()
                .unwrap()
                .active_transactions,
            0
        );
        assert_eq!(store.get(b"aborted").unwrap(), None);
        drop(store);
        let reopened = crate::test_support::retry_lock(|| Store::open(directory.path())).unwrap();
        assert_eq!(reopened.get(b"aborted").unwrap(), None);
        assert_eq!(
            reopened.get(b"follower").unwrap().as_deref(),
            Some(&b"ok"[..])
        );
    }

    #[test]
    fn writer_barrier_poison_fails_closed_and_preserves_recovery() {
        let directory = tempfile::tempdir().unwrap();
        let store = Store::open(directory.path()).unwrap();
        store.put(b"before", b"durable").unwrap();
        assert!(
            std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                let _held = store.writes.write().unwrap();
                panic!("poison barrier");
            }))
            .is_err()
        );
        assert!(store.put(b"after", b"rejected").is_err());
        assert_eq!(
            store.transaction(|_| Ok(())).unwrap_err().to_string(),
            "write barrier poisoned"
        );
        drop(store);
        let reopened = crate::test_support::retry_lock(|| Store::open(directory.path())).unwrap();
        assert_eq!(
            reopened.get(b"before").unwrap().as_deref(),
            Some(&b"durable"[..])
        );
        assert_eq!(reopened.get(b"after").unwrap(), None);
    }

    #[test]
    fn a_deadline_passed_while_waiting_for_the_writer_aborts_before_commit() {
        let directory = tempfile::tempdir().unwrap();
        let store = Arc::new(Store::open(directory.path()).unwrap());
        let writer = store.writes.write().unwrap();
        let waiting = Arc::clone(&store);
        let (staged_tx, staged_rx) = mpsc::channel();
        let (done_tx, done_rx) = mpsc::channel();
        let deadline = Instant::now() + Duration::from_secs(2);
        let worker = thread::spawn(move || {
            let result = waiting.transaction_until(deadline, TransactionMode::Conservative, |tx| {
                tx.put(b"key", b"value")?;
                staged_tx.send(()).map_err(io::Error::other)
            });
            done_tx.send(result).unwrap();
        });
        let staged = staged_rx.recv_timeout(Duration::from_secs(5));
        let early = done_rx.recv_timeout(Duration::from_secs(5));
        drop(writer);
        let returned_while_locked = early.is_ok();
        let result =
            early.unwrap_or_else(|_| done_rx.recv_timeout(Duration::from_secs(5)).unwrap());
        worker.join().unwrap();
        staged.expect("transaction callback did not finish staging");
        assert!(returned_while_locked, "deadline waited for the writer lock");
        assert!(matches!(
            result,
            Err(TimedTransactionError::DeadlineExceeded)
        ));
        assert!(store.get(b"key").unwrap().is_none());
        drop(store);
        assert!(
            Store::open(directory.path())
                .unwrap()
                .get(b"key")
                .unwrap()
                .is_none()
        );
    }

    #[test]
    fn pending_reservation_is_released_during_unwind() {
        let budget = Mutex::new(TransactionBudget::default());
        budget.lock().unwrap().limit = 128;
        let result = std::panic::catch_unwind(|| {
            let _reservation = PendingReservation::acquire(&budget, 100).unwrap();
            panic!("injected staging panic");
        });
        assert!(result.is_err());
        assert_eq!(budget.lock().unwrap().used, 0);
    }

    #[test]
    fn replaced_entries_release_budget_and_rejected_staging_preserves_old_changes() {
        let directory = tempfile::tempdir().unwrap();
        let store = Store::open(directory.path()).unwrap();
        store.transaction_budget.lock().unwrap().limit = 128;
        let outer: io::Result<()> = store.transaction(|outer| {
            outer.put(b"a", &[1; 70])?;
            let rejected: io::Result<()> = store.transaction(|inner| {
                assert!(inner.put(b"b", &[1; 20]).is_err());
                assert_eq!(inner.get(b"b")?, None);
                Err(io::Error::other("abort nested transaction"))
            });
            assert!(rejected.is_err());
            assert!(outer.put(b"a", &[9; 120]).is_err());
            assert_eq!(outer.get(b"a")?.unwrap(), vec![1; 70]);
            outer.put(b"a", &[2; 10])?;
            assert_eq!(outer.get(b"a")?.unwrap(), vec![2; 10]);
            let staged = std::cell::Cell::new(false);
            let admitted: io::Result<()> = store.transaction(|inner| {
                inner.put(b"b", &[3; 70])?;
                staged.set(true);
                Err(io::Error::other("abort nested transaction"))
            });
            assert!(admitted.is_err());
            assert!(staged.get());
            assert_eq!(store.transaction_budget.lock().unwrap().used, 32);
            Err(io::Error::other("abort outer transaction"))
        });
        assert!(outer.is_err());
        assert_eq!(store.transaction_budget.lock().unwrap().used, 0);
        assert_eq!(store.get_many(&[b"a", b"b"]).unwrap(), vec![None, None]);
        store.transaction(|tx| tx.put(b"a", b"committed")).unwrap();
        assert_eq!(store.transaction_budget.lock().unwrap().used, 0);
    }

    #[test]
    fn simultaneous_staging_cannot_oversubscribe_the_shared_budget() {
        let directory = tempfile::tempdir().unwrap();
        let store = Store::open(directory.path()).unwrap();
        // A staged 70-byte value with a one-byte key occupies 92 encoded bytes.
        store.transaction_budget.lock().unwrap().limit = 184;
        let winners = AtomicUsize::new(0);
        let (ready_tx, ready_rx) = mpsc::channel();
        thread::scope(|scope| {
            let mut releases = Vec::new();
            let mut workers = Vec::new();
            for _ in 0..8 {
                let (release_tx, release_rx) = mpsc::channel();
                releases.push(release_tx);
                let (store, winners, ready_tx) = (&store, &winners, ready_tx.clone());
                workers.push(scope.spawn(move || {
                    let result: io::Result<()> = store.transaction(|tx| {
                        if tx.put(b"k", &[7; 70]).is_ok() {
                            winners.fetch_add(1, Ordering::SeqCst);
                        }
                        ready_tx.send(()).unwrap();
                        release_rx.recv_timeout(Duration::from_secs(20)).unwrap();
                        Err(io::Error::other("abort"))
                    });
                    assert!(result.is_err());
                }));
            }
            let ready = (0..8)
                .map(|_| ready_rx.recv_timeout(Duration::from_secs(20)))
                .collect::<Vec<_>>();
            let used = store.transaction_budget.lock().unwrap().used;
            for release in releases {
                let _ = release.send(());
            }
            for worker in workers {
                worker.join().unwrap();
            }
            assert!(ready.into_iter().all(|result| result.is_ok()));
            assert_eq!(winners.load(Ordering::SeqCst), 2);
            assert_eq!(used, 184);
        });
        assert_eq!(store.transaction_budget.lock().unwrap().used, 0);
        assert_eq!(store.get(b"k").unwrap(), None);
    }

    #[test]
    fn callback_panic_releases_transaction_and_snapshot_reservations() {
        let directory = tempfile::tempdir().unwrap();
        let store = Store::open(directory.path()).unwrap();
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _: io::Result<()> = store.transaction(|tx| {
                tx.put(b"a", &[4; 70])?;
                panic!("abort transaction callback");
            });
        }));
        assert!(result.is_err());
        assert_eq!(store.transaction_budget.lock().unwrap().used, 0);
        store.transaction(|tx| tx.put(b"a", b"ok")).unwrap();
        assert_eq!(store.get(b"a").unwrap().as_deref(), Some(&b"ok"[..]));
    }
}
