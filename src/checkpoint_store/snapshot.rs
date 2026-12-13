//! Bounded, process-local snapshots of a checkpoint and its suffix overlay.
use super::*;
use crate::checkpoint_view::MAX_CHECKPOINT_VIEW_BLOCKS;
use std::sync::{Arc, TryLockError, Weak};
use std::time::Instant;

/// Maximum simultaneously active checkpoint snapshots per open store.
pub const MAX_CHECKPOINT_ACTIVE_SNAPSHOTS: usize = 16;
/// Maximum combined checkpoint-directory blocks reserved across active snapshots.
pub const MAX_CHECKPOINT_SNAPSHOT_TOTAL_BLOCKS: usize = 262_144;
/// Maximum combined overlay keys reserved across snapshots, including tombstones.
pub const MAX_CHECKPOINT_SNAPSHOT_TOTAL_OVERLAY_KEYS: usize = 65_536;
/// Maximum combined overlay-key bytes reserved across active snapshots.
pub const MAX_CHECKPOINT_SNAPSHOT_TOTAL_OVERLAY_KEY_BYTES: usize = 16 * 1024 * 1024;

/// Per-open logical checkpoint-snapshot reservation limits and usage.
/// These counters do not cover total memory or other stores.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[non_exhaustive]
pub struct CheckpointSnapshotBudgetStatus {
    /// Maximum concurrent checkpoint snapshots.
    pub active_limit: usize,
    /// Current reserved checkpoint snapshots.
    pub active: usize,
    /// Maximum combined checkpoint block-directory entries reserved.
    pub block_limit: usize,
    /// Block-directory entries currently reserved.
    pub blocks: usize,
    /// Maximum combined suffix-overlay keys reserved.
    pub key_limit: usize,
    /// Overlay keys currently reserved, including tombstones.
    pub keys: usize,
    /// Maximum combined logical overlay-key bytes.
    pub key_byte_limit: usize,
    /// Overlay-key bytes currently reserved.
    pub key_bytes: usize,
}

pub(super) struct SnapshotBudget {
    active: usize,
    blocks: usize,
    keys: usize,
    key_bytes: usize,
    active_limit: usize,
    block_limit: usize,
    key_limit: usize,
    key_byte_limit: usize,
}

impl SnapshotBudget {
    /// Snapshots currently reserved.
    pub(super) fn active(&self) -> usize {
        self.active
    }
}

impl Default for SnapshotBudget {
    fn default() -> Self {
        Self {
            active: 0,
            blocks: 0,
            keys: 0,
            key_bytes: 0,
            active_limit: MAX_CHECKPOINT_ACTIVE_SNAPSHOTS,
            block_limit: MAX_CHECKPOINT_SNAPSHOT_TOTAL_BLOCKS,
            key_limit: MAX_CHECKPOINT_SNAPSHOT_TOTAL_OVERLAY_KEYS,
            key_byte_limit: MAX_CHECKPOINT_SNAPSHOT_TOTAL_OVERLAY_KEY_BYTES,
        }
    }
}

impl SnapshotBudget {
    fn status(&self) -> CheckpointSnapshotBudgetStatus {
        CheckpointSnapshotBudgetStatus {
            active_limit: self.active_limit,
            active: self.active,
            block_limit: self.block_limit,
            blocks: self.blocks,
            key_limit: self.key_limit,
            keys: self.keys,
            key_byte_limit: self.key_byte_limit,
            key_bytes: self.key_bytes,
        }
    }

    fn set_limits(
        &mut self,
        active: usize,
        blocks: usize,
        keys: usize,
        key_bytes: usize,
    ) -> io::Result<()> {
        if active > MAX_CHECKPOINT_ACTIVE_SNAPSHOTS
            || blocks > MAX_CHECKPOINT_SNAPSHOT_TOTAL_BLOCKS
            || keys > MAX_CHECKPOINT_SNAPSHOT_TOTAL_OVERLAY_KEYS
            || key_bytes > MAX_CHECKPOINT_SNAPSHOT_TOTAL_OVERLAY_KEY_BYTES
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "checkpoint snapshot budget exceeds hard maximum",
            ));
        }
        if active < self.active
            || blocks < self.blocks
            || keys < self.keys
            || key_bytes < self.key_bytes
        {
            return Err(io::Error::new(
                io::ErrorKind::WouldBlock,
                "checkpoint snapshot budget is below current reservations",
            ));
        }
        self.active_limit = active;
        self.block_limit = blocks;
        self.key_limit = keys;
        self.key_byte_limit = key_bytes;
        Ok(())
    }

    fn reserve(&mut self, blocks: usize, keys: usize, key_bytes: usize) -> io::Result<()> {
        if self.active >= self.active_limit
            || blocks > self.block_limit - self.blocks
            || keys > self.key_limit - self.keys
            || key_bytes > self.key_byte_limit - self.key_bytes
        {
            return Err(io::Error::other(
                "aggregate checkpoint snapshot limit exceeded",
            ));
        }
        self.active += 1;
        self.blocks += blocks;
        self.keys += keys;
        self.key_bytes += key_bytes;
        Ok(())
    }

    fn release(&mut self, blocks: usize, keys: usize, key_bytes: usize) {
        self.active -= 1;
        self.blocks -= blocks;
        self.keys -= keys;
        self.key_bytes -= key_bytes;
    }
}

struct Reservation<'a> {
    store: &'a CheckpointStore,
    blocks: usize,
    keys: usize,
    key_bytes: usize,
    active: bool,
}

impl Drop for Reservation<'_> {
    fn drop(&mut self) {
        if self.active {
            self.store
                .snapshot_budget
                .lock()
                .unwrap_or_else(|poison| poison.into_inner())
                .release(self.blocks, self.keys, self.key_bytes);
        }
    }
}

/// A stable process-local checkpoint-backed view borrowing its store.
///
/// It shares the verified checkpoint file, block directory and captured
/// suffix overlay. The writer detaches a shared overlay before appending.
/// Captured log locations remain valid
/// because the live source log is append-only. Snapshots cannot outlive the
/// store or survive reopening and do not provide write transactions. Limits
/// count each snapshot's logical blocks and overlay entries, even when the
/// checkpoint is shared. Allocator overhead and other memory are separate.
/// Expired idle snapshots are reclaimed by a later snapshot request, an
/// explicit reaping call or an optionally started worker.
pub struct CheckpointSnapshot<'a> {
    store: SnapshotOwner<'a>,
    state: Arc<RwLock<SnapshotData>>,
}

// An owned snapshot keeps its generation's store alive, including its open
// log, checkpoint and lock descriptors, after an online handoff retires it.
enum SnapshotOwner<'a> {
    Borrowed(&'a CheckpointStore),
    Owned(Arc<CheckpointStore>),
}

impl std::ops::Deref for SnapshotOwner<'_> {
    type Target = CheckpointStore;

    fn deref(&self) -> &CheckpointStore {
        match self {
            Self::Borrowed(store) => store,
            Self::Owned(store) => store,
        }
    }
}

pub(super) type SnapshotRegistry = Vec<Weak<RwLock<SnapshotData>>>;

#[derive(Clone, Copy, PartialEq, Eq)]
enum SnapshotStatus {
    Active,
    Expired,
    Cancelled,
}

pub(super) struct SnapshotData {
    view: Option<RecoveredCheckpointView>,
    blocks: usize,
    keys: usize,
    key_bytes: usize,
    deadline: Option<Instant>,
    status: SnapshotStatus,
}

impl SnapshotData {
    fn release(&mut self, store: &CheckpointStore, status: SnapshotStatus) {
        if self.status == SnapshotStatus::Active {
            drop(self.view.take());
            store
                .snapshot_budget
                .lock()
                .unwrap_or_else(|poison| poison.into_inner())
                .release(self.blocks, self.keys, self.key_bytes);
        }
        self.status = status;
    }
}

impl CheckpointSnapshot<'_> {
    fn view(&self) -> io::Result<RwLockReadGuard<'_, SnapshotData>> {
        let data = self
            .state
            .read()
            .map_err(|_| io::Error::other("checkpoint snapshot state poisoned"))?;
        if data.status == SnapshotStatus::Cancelled {
            return Err(io::Error::other("checkpoint snapshot cancelled"));
        }
        if data.status == SnapshotStatus::Expired
            || data
                .deadline
                .is_some_and(|deadline| Instant::now() >= deadline)
        {
            return Err(io::Error::new(
                io::ErrorKind::TimedOut,
                "checkpoint snapshot expired",
            ));
        }
        Ok(data)
    }

    /// Reads one key from the captured state.
    pub fn get(&self, key: &[u8]) -> io::Result<Option<Vec<u8>>> {
        self.get_admitted(key, |_| Ok(()))
    }

    pub(crate) fn get_admitted(
        &self,
        key: &[u8],
        admit: impl FnMut(usize) -> io::Result<()>,
    ) -> io::Result<Option<Vec<u8>>> {
        let _admission = self.store.direct_reads.acquire_snapshot()?;
        let data = self.view()?;
        let _healthy = self.store.read()?;
        data.view
            .as_ref()
            .expect("active snapshot has a view")
            .get_admitted(key, admit)
    }

    /// Reads up to 1,024 keys, preserving order and duplicates. The combined
    /// key and value bytes are capped at 32 MiB; errors return no partial result.
    pub fn get_many(&self, keys: &[&[u8]]) -> io::Result<Vec<Option<Vec<u8>>>> {
        if keys.len() > MAX_SCAN_ENTRIES {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "too many keys in bulk read",
            ));
        }
        for key in keys {
            record::validate_key(key)?;
        }
        let _admission = self.store.direct_reads.acquire_snapshot()?;
        let data = self.view()?;
        let _healthy = self.store.read()?;
        data.view
            .as_ref()
            .expect("active snapshot has a view")
            .prepare_many(keys, usize::MAX)?
            .finish()
    }

    /// Reads a stable ordered page. Bounds are exclusive; continue until empty.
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
        admit: impl FnMut(&[u8], usize) -> bool,
    ) -> io::Result<Vec<Entry>> {
        let _admission = self.store.direct_reads.acquire_snapshot()?;
        let data = self.view()?;
        let _healthy = self.store.read()?;
        data.view
            .as_ref()
            .expect("active snapshot has a view")
            .scan_admitted(after, before, limit, admit)
    }

    pub(crate) fn with_point_session<T>(
        &self,
        action: impl FnOnce(&mut CheckpointSnapshotPointSession<'_>) -> io::Result<T>,
    ) -> io::Result<T> {
        let _admission = self.store.direct_reads.acquire_snapshot()?;
        let data = self.view()?;
        let _healthy = self.store.read()?;
        let view = data.view.as_ref().expect("active snapshot has a view");
        let mut session = CheckpointSnapshotPointSession {
            view,
            deadline: data.deadline,
            lookup: view.base.lookup(),
            read_ahead: crate::log::LogReadAhead::new(&view.base.log),
        };
        action(&mut session)
    }

    /// Releases the captured view and its reservation. Repeated calls are safe.
    pub fn cancel(&mut self) {
        self.state
            .write()
            .unwrap_or_else(|poison| poison.into_inner())
            .release(&self.store, SnapshotStatus::Cancelled);
    }
}

pub(crate) struct CheckpointSnapshotPointSession<'a> {
    view: &'a RecoveredCheckpointView,
    deadline: Option<Instant>,
    lookup: crate::checkpoint_view::CheckpointLookup<'a>,
    read_ahead: crate::log::LogReadAhead<'a>,
}

impl CheckpointSnapshotPointSession<'_> {
    pub(crate) fn get_admitted_with_peek(
        &mut self,
        key: &[u8],
        mut admit: impl FnMut(usize) -> io::Result<()>,
        peek_keys: impl FnOnce(&mut dyn FnMut(&[u8]) -> bool),
    ) -> io::Result<Option<Vec<u8>>> {
        record::validate_key(key)?;
        if self
            .deadline
            .is_some_and(|deadline| Instant::now() >= deadline)
        {
            return Err(io::Error::new(
                io::ErrorKind::TimedOut,
                "checkpoint snapshot expired",
            ));
        }
        let (location, inline) = match self.view.suffix_location(key)? {
            Some(location) => (location, None),
            None => self.lookup.point_entry(key)?,
        };
        let Some(location) = location else {
            return Ok(None);
        };
        admit(location.length())?;
        if let Some(bytes) = inline {
            return Ok(Some(bytes.to_vec()));
        }
        let value = self.read_ahead.read_with_peek(location, |push| {
            peek_keys(&mut |next_key| {
                let next_loc = match self.view.overlay_hint(next_key) {
                    // Only a delta run could answer: stop hinting.
                    Err(()) => return false,
                    Ok(Some(loc)) => loc,
                    Ok(None) => self.lookup.log_location_if_loaded(next_key),
                };
                if let Some(next_loc) = next_loc {
                    push(next_loc)
                } else {
                    true
                }
            });
        })?;
        Ok(Some(value))
    }
}

impl CheckpointSnapshot<'_> {
    /// Converts a view captured from `store` into one that owns the store.
    pub(super) fn into_owned(mut self, store: Arc<CheckpointStore>) -> CheckpointSnapshot<'static> {
        assert!(
            std::ptr::eq::<CheckpointStore>(&*self.store, &*store),
            "snapshot ownership requires its capturing store"
        );
        // Leave an inert state behind so dropping the borrowed form releases
        // nothing; the owned form cancels the captured state when dropped.
        let state = std::mem::replace(
            &mut self.state,
            Arc::new(RwLock::new(SnapshotData {
                view: None,
                blocks: 0,
                keys: 0,
                key_bytes: 0,
                deadline: None,
                status: SnapshotStatus::Cancelled,
            })),
        );
        drop(self);
        CheckpointSnapshot {
            store: SnapshotOwner::Owned(store),
            state,
        }
    }

    /// Runs `inspect` on the captured view and its overlay key bytes.
    pub(super) fn with_captured<T>(
        &self,
        inspect: impl FnOnce(&RecoveredCheckpointView, usize) -> io::Result<T>,
    ) -> io::Result<T> {
        let data = self.view()?;
        inspect(
            data.view.as_ref().expect("active snapshot has a view"),
            data.key_bytes,
        )
    }
}

impl Drop for CheckpointSnapshot<'_> {
    fn drop(&mut self) {
        self.cancel();
    }
}

impl CheckpointStore {
    /// Reports per-open checkpoint-snapshot reservation limits and usage.
    /// Expired views may remain reserved until reaped, cancelled or dropped.
    pub fn snapshot_budget_status(&self) -> io::Result<CheckpointSnapshotBudgetStatus> {
        Ok(self
            .snapshot_budget
            .lock()
            .map_err(|_| io::Error::other("checkpoint snapshot budget poisoned"))?
            .status())
    }

    /// Sets aggregate active, block, overlay-key and key-byte limits. A
    /// reduction below existing reservations returns `WouldBlock` unchanged.
    /// Zero can reject new snapshots. These per-open logical limits reset on
    /// reopen and do not bound total memory, log size or project resources.
    pub fn set_snapshot_budget_limits(
        &self,
        active: usize,
        blocks: usize,
        keys: usize,
        key_bytes: usize,
    ) -> io::Result<()> {
        self.snapshot_budget
            .lock()
            .map_err(|_| io::Error::other("checkpoint snapshot budget poisoned"))?
            .set_limits(active, blocks, keys, key_bytes)
    }

    /// Captures a stable view with the checkpoint store's hard per-view caps.
    pub fn snapshot(&self) -> io::Result<CheckpointSnapshot<'_>> {
        self.snapshot_with_limits(
            MAX_CHECKPOINT_VIEW_BLOCKS,
            MAX_RECOVERED_VIEW_TAIL_KEYS,
            MAX_RECOVERED_VIEW_TAIL_KEY_BYTES,
        )
    }

    /// Captures a snapshot with lower per-view block, overlay-key and key-byte caps.
    pub fn snapshot_with_limits(
        &self,
        max_blocks: usize,
        max_keys: usize,
        max_key_bytes: usize,
    ) -> io::Result<CheckpointSnapshot<'_>> {
        self.snapshot_internal(max_blocks, max_keys, max_key_bytes, None)
    }

    /// Captures a snapshot with an operation-boundary monotonic deadline.
    /// Reads begun after expiry fail; in-flight reads and I/O are not interrupted.
    /// A later snapshot request or explicit reaping call reclaims an expired
    /// view when it is not being read. An optional worker can also schedule checks.
    pub fn snapshot_until(&self, deadline: Instant) -> io::Result<CheckpointSnapshot<'_>> {
        self.snapshot_internal(
            MAX_CHECKPOINT_VIEW_BLOCKS,
            MAX_RECOVERED_VIEW_TAIL_KEYS,
            MAX_RECOVERED_VIEW_TAIL_KEY_BYTES,
            Some(deadline),
        )
    }

    fn snapshot_internal(
        &self,
        max_blocks: usize,
        max_keys: usize,
        max_key_bytes: usize,
        deadline: Option<Instant>,
    ) -> io::Result<CheckpointSnapshot<'_>> {
        self.snapshot_using(max_blocks, max_keys, max_key_bytes, deadline, |base| {
            Ok(base.for_snapshot())
        })
    }

    fn snapshot_using(
        &self,
        max_blocks: usize,
        max_keys: usize,
        max_key_bytes: usize,
        deadline: Option<Instant>,
        capture_base: impl FnOnce(&CheckpointView) -> io::Result<CheckpointView>,
    ) -> io::Result<CheckpointSnapshot<'_>> {
        if max_blocks > MAX_CHECKPOINT_VIEW_BLOCKS
            || max_keys > MAX_RECOVERED_VIEW_TAIL_KEYS
            || max_key_bytes > MAX_RECOVERED_VIEW_TAIL_KEY_BYTES
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "checkpoint snapshot limits exceed supported maximum",
            ));
        }
        if deadline.is_some_and(|deadline| Instant::now() >= deadline) {
            return Err(io::Error::new(
                io::ErrorKind::TimedOut,
                "checkpoint snapshot expired",
            ));
        }
        self.reap_expired_snapshots()?;
        let state = self.read()?;
        let blocks = state.view.base.block_count();
        let keys = state.view.overlay.len();
        let key_bytes = state.overlay_key_bytes;
        if blocks > max_blocks || keys > max_keys || key_bytes > max_key_bytes {
            return Err(io::Error::other(
                "checkpoint snapshot per-view limit exceeded",
            ));
        }
        self.snapshot_budget
            .lock()
            .map_err(|_| io::Error::other("checkpoint snapshot budget poisoned"))?
            .reserve(blocks, keys, key_bytes)?;
        let mut reservation = Reservation {
            store: self,
            blocks,
            keys,
            key_bytes,
            active: true,
        };
        let view = RecoveredCheckpointView {
            base: capture_base(&state.view.base)?,
            deltas: Arc::clone(&state.view.deltas),
            overlay: Arc::clone(&state.view.overlay),
            tail_bytes: state.view.tail_bytes,
            tail_operations: state.view.tail_operations,
        };
        let snapshot = CheckpointSnapshot {
            store: SnapshotOwner::Borrowed(self),
            state: Arc::new(RwLock::new(SnapshotData {
                view: Some(view),
                blocks,
                keys,
                key_bytes,
                deadline,
                status: SnapshotStatus::Active,
            })),
        };
        reservation.active = false;
        if deadline.is_some_and(|deadline| Instant::now() >= deadline) {
            return Err(io::Error::new(
                io::ErrorKind::TimedOut,
                "checkpoint snapshot expired",
            ));
        }
        if deadline.is_some() {
            let mut registry = self
                .snapshot_registry
                .lock()
                .map_err(|_| io::Error::other("checkpoint snapshot registry poisoned"))?;
            registry.retain(|weak| {
                let Some(state) = weak.upgrade() else {
                    return false;
                };
                match state.try_read() {
                    Ok(data) => data.status == SnapshotStatus::Active,
                    Err(TryLockError::WouldBlock) => true,
                    Err(TryLockError::Poisoned(error)) => {
                        error.into_inner().status == SnapshotStatus::Active
                    }
                }
            });
            if registry.len() >= MAX_CHECKPOINT_ACTIVE_SNAPSHOTS {
                return Err(io::Error::other(
                    "checkpoint snapshot deadline registry temporarily full",
                ));
            }
            registry.push(Arc::downgrade(&snapshot.state));
        }
        Ok(snapshot)
    }

    /// Reclaims expired snapshots not currently in use. Busy views are skipped;
    /// call again later. This does not reclaim or compact the source log.
    pub fn reap_expired_snapshots(&self) -> io::Result<usize> {
        let mut registry = self
            .snapshot_registry
            .lock()
            .map_err(|_| io::Error::other("checkpoint snapshot registry poisoned"))?;
        let mut reaped = 0;
        registry.retain(|weak| {
            let Some(state) = weak.upgrade() else {
                return false;
            };
            let mut data = match state.try_write() {
                Ok(data) => data,
                Err(TryLockError::WouldBlock) => return true,
                Err(TryLockError::Poisoned(error)) => error.into_inner(),
            };
            if data.status != SnapshotStatus::Active {
                return false;
            }
            if data
                .deadline
                .is_some_and(|deadline| Instant::now() >= deadline)
            {
                data.release(self, SnapshotStatus::Expired);
                reaped += 1;
                return false;
            }
            true
        });
        Ok(reaped)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Store;

    fn fixture() -> (tempfile::TempDir, CheckpointStore) {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("store");
        let checkpoint = dir.path().join("checkpoint");
        let ordinary = Store::open(&path).unwrap();
        ordinary.put(b"base", b"value").unwrap();
        let digest = ordinary.checkpoint_to(&checkpoint).unwrap();
        drop(ordinary);
        let store =
            crate::test_support::retry_lock(|| CheckpointStore::open(&path, &checkpoint, &digest))
                .unwrap();
        store.put(b"suffix", b"value").unwrap();
        (dir, store)
    }

    #[test]
    fn snapshots_share_a_suffix_until_a_writer_needs_to_mutate_it() {
        let (_dir, store) = fixture();
        store.delete(b"base").unwrap();
        let first = store.snapshot().unwrap();
        let second = store.snapshot().unwrap();
        let old = Arc::clone(&first.state.read().unwrap().view.as_ref().unwrap().overlay);
        assert!(Arc::ptr_eq(&old, &store.read().unwrap().view.overlay));
        assert!(Arc::ptr_eq(
            &old,
            &second.state.read().unwrap().view.as_ref().unwrap().overlay
        ));
        assert_eq!(store.snapshot_budget_status().unwrap().keys, 4);

        store
            .write_batch(&[
                crate::BatchOperation::Delete { key: b"suffix" },
                crate::BatchOperation::Put {
                    key: b"base",
                    value: b"new",
                },
            ])
            .unwrap();
        {
            let live = store.read().unwrap();
            assert!(!Arc::ptr_eq(&old, &live.view.overlay));
            for key in [b"base".as_slice(), b"suffix".as_slice()] {
                let (old_key, _) = old.get_key_value(key).unwrap();
                let (live_key, _) = live.view.overlay.get_key_value(key).unwrap();
                assert!(Arc::ptr_eq(old_key, live_key));
            }
        }
        for view in [&first, &second] {
            assert_eq!(view.get(b"base").unwrap(), None);
            assert_eq!(view.get(b"suffix").unwrap().as_deref(), Some(&b"value"[..]));
        }
        assert_eq!(store.get(b"base").unwrap().as_deref(), Some(&b"new"[..]));
        assert_eq!(store.get(b"suffix").unwrap(), None);
        assert_eq!(store.snapshot_budget_status().unwrap().keys, 4);
    }

    #[test]
    fn snapshot_creation_error_and_panic_release_all_reservations() {
        let (_dir, store) = fixture();
        let failed = store.snapshot_using(
            MAX_CHECKPOINT_VIEW_BLOCKS,
            MAX_RECOVERED_VIEW_TAIL_KEYS,
            MAX_RECOVERED_VIEW_TAIL_KEY_BYTES,
            None,
            |_| Err(io::Error::other("injected snapshot capture error")),
        );
        assert!(failed.is_err());
        assert_eq!(store.snapshot_budget.lock().unwrap().active, 0);
        let panic = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _ = store.snapshot_using(
                MAX_CHECKPOINT_VIEW_BLOCKS,
                MAX_RECOVERED_VIEW_TAIL_KEYS,
                MAX_RECOVERED_VIEW_TAIL_KEY_BYTES,
                None,
                |_| panic!("injected snapshot capture panic"),
            );
        }));
        assert!(panic.is_err());
        let budget = store.snapshot_budget.lock().unwrap();
        assert_eq!(
            (budget.active, budget.blocks, budget.keys, budget.key_bytes),
            (0, 0, 0, 0)
        );
        drop(budget);
        store.snapshot().unwrap();
    }

    #[test]
    fn aggregate_block_key_and_byte_limits_reject_without_leaking_capacity() {
        let (_dir, store) = fixture();
        for dimension in 0..3 {
            {
                let mut budget = store.snapshot_budget.lock().unwrap();
                match dimension {
                    0 => budget.blocks = MAX_CHECKPOINT_SNAPSHOT_TOTAL_BLOCKS,
                    1 => budget.keys = MAX_CHECKPOINT_SNAPSHOT_TOTAL_OVERLAY_KEYS,
                    _ => budget.key_bytes = MAX_CHECKPOINT_SNAPSHOT_TOTAL_OVERLAY_KEY_BYTES,
                }
            }
            assert!(store.snapshot().is_err());
            let mut budget = store.snapshot_budget.lock().unwrap();
            assert_eq!(budget.active, 0);
            *budget = SnapshotBudget::default();
        }
        store.snapshot().unwrap();
    }

    #[test]
    fn expiry_during_snapshot_creation_releases_its_reservation() {
        use std::time::Duration;
        let (_dir, store) = fixture();
        let deadline = Instant::now() + Duration::from_millis(50);
        let result = store.snapshot_using(
            MAX_CHECKPOINT_VIEW_BLOCKS,
            MAX_RECOVERED_VIEW_TAIL_KEYS,
            MAX_RECOVERED_VIEW_TAIL_KEY_BYTES,
            Some(deadline),
            |base| {
                std::thread::sleep(
                    deadline.saturating_duration_since(Instant::now()) + Duration::from_millis(2),
                );
                Ok(base.for_snapshot())
            },
        );
        assert_eq!(result.err().unwrap().kind(), io::ErrorKind::TimedOut);
        let budget = store.snapshot_budget.lock().unwrap();
        assert_eq!(
            (budget.active, budget.blocks, budget.keys, budget.key_bytes),
            (0, 0, 0, 0)
        );
        drop(budget);
        store.snapshot().unwrap();
    }

    #[test]
    fn reaping_skips_busy_views_and_releases_them_after_reads_finish() {
        use std::time::Duration;
        let (_dir, store) = fixture();
        let deadline = Instant::now() + Duration::from_millis(100);
        let snapshot = store.snapshot_until(deadline).unwrap();
        let busy = snapshot.state.read().unwrap();
        std::thread::sleep(
            deadline.saturating_duration_since(Instant::now()) + Duration::from_millis(2),
        );
        assert_eq!(store.reap_expired_snapshots().unwrap(), 0);
        assert_eq!(store.snapshot_budget.lock().unwrap().active, 1);
        drop(busy);
        assert_eq!(store.reap_expired_snapshots().unwrap(), 1);
        assert_eq!(store.snapshot_budget.lock().unwrap().active, 0);
        assert_eq!(
            snapshot.get(b"base").unwrap_err().kind(),
            io::ErrorKind::TimedOut
        );
        assert_eq!(store.reap_expired_snapshots().unwrap(), 0);
    }
    #[test]
    fn background_reaper_skips_busy_expired_views_until_the_next_check() {
        use std::sync::Arc;
        use std::time::{Duration, Instant};
        let (_dir, store) = fixture();
        let store = Arc::new(store);
        let snapshot = store
            .snapshot_until(Instant::now() + Duration::from_secs(60))
            .unwrap();
        snapshot.state.write().unwrap().deadline = Some(Instant::now());
        let active_read = snapshot.state.read().unwrap();
        let worker = store
            .start_snapshot_reaper(Duration::from_secs(3600))
            .unwrap();
        worker.request_check().unwrap();
        let timeout = Instant::now() + Duration::from_secs(10);
        while worker.status().checks < 1 {
            assert!(Instant::now() < timeout);
            std::thread::sleep(Duration::from_millis(1));
        }
        assert_eq!(worker.status().reaped, 0);
        assert_eq!(store.snapshot_budget.lock().unwrap().active, 1);
        drop(active_read);
        worker.request_check().unwrap();
        while worker.status().checks < 2 {
            assert!(Instant::now() < timeout);
            std::thread::sleep(Duration::from_millis(1));
        }
        assert_eq!(worker.stop().unwrap().reaped, 1);
        assert_eq!(
            snapshot.get(b"base").unwrap_err().kind(),
            io::ErrorKind::TimedOut
        );
        assert_eq!(store.snapshot_budget.lock().unwrap().active, 0);
    }

    #[test]
    fn background_reaper_races_with_cancellation_and_drop_without_leaking_budget() {
        use std::sync::Arc;
        use std::sync::atomic::{AtomicUsize, Ordering};
        use std::time::{Duration, Instant};
        let (_dir, store) = fixture();
        let store = Arc::new(store);
        let worker = store
            .start_snapshot_reaper(Duration::from_millis(1))
            .unwrap();
        let admitted = AtomicUsize::new(0);
        std::thread::scope(|scope| {
            for _ in 0..8 {
                let (store, admitted) = (&store, &admitted);
                scope.spawn(move || {
                    for i in 0..100 {
                        if let Ok(mut snapshot) =
                            store.snapshot_until(Instant::now() + Duration::from_secs(60))
                        {
                            admitted.fetch_add(1, Ordering::Relaxed);
                            snapshot.state.write().unwrap().deadline = Some(Instant::now());
                            std::thread::yield_now();
                            if i % 2 == 0 {
                                snapshot.cancel();
                            }
                        }
                    }
                });
            }
        });
        let status = worker.stop().unwrap();
        assert!(status.last_error.is_none());
        assert!(admitted.load(Ordering::Relaxed) > 0);
        store.reap_expired_snapshots().unwrap();
        let budget = store.snapshot_budget.lock().unwrap();
        assert_eq!(
            (budget.active, budget.blocks, budget.keys, budget.key_bytes),
            (0, 0, 0, 0)
        );
        assert!(store.snapshot_registry.lock().unwrap().is_empty());
    }
}
