//! Experimental background maintenance for delta mode and bounded waits for
//! writers when the delta chain is full.
//!
//! One worker thread runs [`CheckpointStore::run_delta_maintenance`] when a
//! run is published. A writer whose append is refused because the chain is
//! full (always before anything is appended) releases every lock, waits for
//! the worker to finish a step or for its deadline, and retries from the
//! start; on timeout it returns the refusal with the log unchanged. Stopping
//! the worker or a failed step wakes every waiter.
use super::CheckpointStore;
use super::delta_store::MaintenanceOutcome;
use std::io;
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

/// Marks the refusal of an append because the delta chain is full.
#[derive(Debug)]
pub(crate) struct DeltaChainFull;

impl std::fmt::Display for DeltaChainFull {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("delta chain is full and no merge has made room")
    }
}

impl std::error::Error for DeltaChainFull {}

pub(crate) fn chain_full() -> io::Error {
    io::Error::new(io::ErrorKind::StorageFull, DeltaChainFull)
}

fn is_chain_full(error: &io::Error) -> bool {
    error
        .get_ref()
        .is_some_and(|inner| inner.is::<DeltaChainFull>())
}

#[derive(Default)]
struct CapacityState {
    // Advances after every maintenance step and on worker stop.
    generation: u64,
    requested: bool,
    replay_enabled: bool,
    replay_requested: bool,
    worker: bool,
    stopping: bool,
    paused: bool,
    waiting: usize,
    waits: u64,
    rejections: u64,
}

/// Experimental `EMDA_PROBE_DELTA_TIMELINE=1`: maintenance steps and slow
/// group commits are written to standard error with wall-clock times, to
/// relate client latency to store events. Diagnostic only.
pub(crate) fn timeline() -> bool {
    static ON: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    *ON.get_or_init(|| std::env::var_os("EMDA_PROBE_DELTA_TIMELINE").is_some_and(|v| v == "1"))
}

pub(crate) fn unix_ms() -> u128 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |elapsed| elapsed.as_millis())
}

/// Shared between a store, its writers and its maintenance worker.
#[derive(Default)]
pub(crate) struct Capacity {
    state: Mutex<CapacityState>,
    changed: Condvar,
    /// Runs and bases staged by in-flight maintenance, outside the gate.
    pub(crate) staging: Mutex<Vec<std::path::PathBuf>>,
    /// How long a writer waits for a full chain; `None` is 30 seconds.
    pub(crate) write_wait: Mutex<Option<Duration>>,
    /// The optional byte quota over the log and every store file.
    pub(crate) quota: Mutex<super::delta_quota::QuotaState>,
    /// The experimental group commit for independent point writes.
    pub(crate) group: super::commit::group::Group,
    /// Experimental: folds and reclaims write `EMDAIDX2` with small values
    /// inline in the base checkpoint.
    pub(crate) inline_values: std::sync::atomic::AtomicBool,
}

pub(super) const REPLAY_THRESHOLD: u64 = 56 << 20;

impl Capacity {
    pub(super) fn request_replay(&self, before: u64, after: u64) {
        if before < REPLAY_THRESHOLD && after >= REPLAY_THRESHOLD {
            let mut state = self.lock();
            if state.worker && state.replay_enabled && !state.stopping {
                state.replay_requested = true;
                state.requested = true;
                self.changed.notify_all();
            }
        }
    }

    fn lock(&self) -> MutexGuard<'_, CapacityState> {
        self.state
            .lock()
            .unwrap_or_else(|poison| poison.into_inner())
    }

    /// Asks the worker, if any, to run maintenance.
    pub(crate) fn request(&self) {
        let mut state = self.lock();
        state.requested = true;
        self.changed.notify_all();
    }

    fn generation(&self) -> u64 {
        self.lock().generation
    }

    fn advance(&self) {
        let mut state = self.lock();
        state.generation = state.generation.wrapping_add(1);
        self.changed.notify_all();
    }

    // Waits until a maintenance step completes after `seen`, the worker
    // stops, or `deadline`. False means retrying cannot help.
    fn wait_for_progress(&self, seen: u64, deadline: Instant) -> bool {
        let mut state = self.lock();
        if !state.worker || state.stopping {
            state.rejections += 1;
            return false;
        }
        state.requested = true;
        state.waiting += 1;
        state.waits += 1;
        self.changed.notify_all();
        while state.generation == seen && state.worker && !state.stopping {
            let now = Instant::now();
            if now >= deadline {
                break;
            }
            state = self
                .changed
                .wait_timeout(state, deadline - now)
                .unwrap_or_else(|poison| poison.into_inner())
                .0;
        }
        state.waiting -= 1;
        let progressed = state.generation != seen && state.worker && !state.stopping;
        if !progressed {
            state.rejections += 1;
        }
        progressed
    }
}

/// Counters of a delta maintenance worker. Durations, CPU and I/O cover the
/// worker's maintenance steps only.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
#[doc(hidden)]
pub struct DeltaWorkerStatus {
    pub steps: u64,
    pub merges: u64,
    pub folds: u64,
    pub stale: u64,
    pub errors: u64,
    pub last_error: Option<String>,
    pub busy: Duration,
    pub longest_step: Duration,
    /// Thread CPU time in clock ticks, where the platform reports it.
    pub cpu_ticks: u64,
    pub read_bytes: u64,
    pub write_bytes: u64,
    /// The fold steps alone: total and longest duration, read and written
    /// bytes (where the platform reports thread I/O).
    pub fold_busy: Duration,
    pub longest_fold: Duration,
    pub fold_read_bytes: u64,
    pub fold_write_bytes: u64,
    /// Writers that waited for capacity, and appends refused after waiting
    /// or without a worker.
    pub waits: u64,
    pub rejections: u64,
    pub waiting: usize,
    pub stopped: bool,
}

/// A running delta maintenance worker; dropping it stops the thread.
#[doc(hidden)]
pub struct DeltaMaintenanceWorker {
    store: Arc<CheckpointStore>,
    status: Arc<Mutex<DeltaWorkerStatus>>,
    thread: Option<JoinHandle<()>>,
}

// CPU ticks and I/O bytes of the calling thread (Linux).
fn thread_usage() -> Option<(u64, u64, u64)> {
    #[cfg(target_os = "linux")]
    {
        let stat = std::fs::read_to_string("/proc/thread-self/stat").ok()?;
        let fields: Vec<&str> = stat.rsplit_once(')')?.1.split_whitespace().collect();
        let cpu = fields.get(11)?.parse::<u64>().ok()? + fields.get(12)?.parse::<u64>().ok()?;
        let io = std::fs::read_to_string("/proc/thread-self/io").ok()?;
        let field = |name: &str| -> Option<u64> {
            io.lines()
                .find(|line| line.starts_with(name))?
                .split_whitespace()
                .nth(1)?
                .parse()
                .ok()
        };
        Some((cpu, field("read_bytes:")?, field("write_bytes:")?))
    }
    #[cfg(not(target_os = "linux"))]
    {
        None
    }
}

impl DeltaMaintenanceWorker {
    pub fn status(&self) -> DeltaWorkerStatus {
        let mut status = self
            .status
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .clone();
        let capacity = self.store.delta_capacity.lock();
        status.waits = capacity.waits;
        status.rejections = capacity.rejections;
        status.waiting = capacity.waiting;
        status
    }

    /// Holds maintenance steps until [`Self::resume`]; for tests.
    pub fn pause(&self) {
        self.store.delta_capacity.lock().paused = true;
    }

    pub fn resume(&self) {
        let capacity = &self.store.delta_capacity;
        capacity.lock().paused = false;
        capacity.changed.notify_all();
    }

    /// Stops the worker, waking every waiting writer.
    pub fn stop(mut self) -> DeltaWorkerStatus {
        self.shutdown();
        self.status()
    }

    fn shutdown(&mut self) {
        {
            let mut state = self.store.delta_capacity.lock();
            state.stopping = true;
            self.store.delta_capacity.changed.notify_all();
        }
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
        let mut state = self.store.delta_capacity.lock();
        state.worker = false;
        state.stopping = false;
        state.paused = false;
        state.generation = state.generation.wrapping_add(1);
        self.store.delta_capacity.changed.notify_all();
        drop(state);
        self.status
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .stopped = true;
    }
}

impl Drop for DeltaMaintenanceWorker {
    fn drop(&mut self) {
        if self.thread.is_some() {
            self.shutdown();
        }
    }
}

enum Step {
    ReplayPublished,
    ReplaySkipped,
    Maintenance(MaintenanceOutcome),
}

fn worker_loop(store: Arc<CheckpointStore>, status: Arc<Mutex<DeltaWorkerStatus>>) {
    let capacity = Arc::clone(&store.delta_capacity);
    loop {
        let mut replay = {
            let mut state = capacity.lock();
            while (!state.requested || state.paused) && !state.stopping {
                state = capacity
                    .changed
                    .wait(state)
                    .unwrap_or_else(|poison| poison.into_inner());
            }
            if state.stopping {
                return;
            }
            state.requested = false;
            std::mem::take(&mut state.replay_requested)
        };
        loop {
            if capacity.lock().stopping {
                return;
            }
            let usage = thread_usage();
            let started = Instant::now();
            // Consume once per crossing. Even a refused speculative step
            // must allow ordinary merge/fold work to make progress.
            let was_replay = std::mem::take(&mut replay);
            let outcome = if was_replay {
                store
                    .overlap(
                        || {
                            let state = capacity.lock();
                            state.stopping || state.paused
                        },
                        || {},
                    )
                    .map(|published| {
                        if published {
                            Step::ReplayPublished
                        } else {
                            Step::ReplaySkipped
                        }
                    })
            } else {
                store.run_delta_maintenance().map(Step::Maintenance)
            };
            let elapsed = started.elapsed();
            if timeline() && !matches!(outcome, Ok(Step::Maintenance(MaintenanceOutcome::Idle))) {
                let diagnostic = match &outcome {
                    Ok(Step::ReplayPublished) => "Ok(ReplayPublished)".to_owned(),
                    Ok(Step::ReplaySkipped) => "Ok(ReplaySkipped)".to_owned(),
                    Ok(Step::Maintenance(step)) => format!("Ok({step:?})"),
                    Err(error) => format!("Err({:?})", error.kind()),
                };
                eprintln!(
                    "DELTA_TIMELINE step end_unix_ms={} ms={} outcome={diagnostic}",
                    unix_ms(),
                    elapsed.as_millis(),
                );
            }
            let after = thread_usage();
            let mut current = status.lock().unwrap_or_else(|p| p.into_inner());
            current.steps += 1;
            current.busy += elapsed;
            current.longest_step = current.longest_step.max(elapsed);
            let io = match (usage, after) {
                (Some(before), Some(after)) => {
                    current.cpu_ticks += after.0.saturating_sub(before.0);
                    current.read_bytes += after.1.saturating_sub(before.1);
                    current.write_bytes += after.2.saturating_sub(before.2);
                    (
                        after.1.saturating_sub(before.1),
                        after.2.saturating_sub(before.2),
                    )
                }
                _ => (0, 0),
            };
            if matches!(
                outcome,
                Ok(Step::Maintenance(MaintenanceOutcome::Folded { .. }))
            ) {
                current.fold_busy += elapsed;
                current.longest_fold = current.longest_fold.max(elapsed);
                current.fold_read_bytes += io.0;
                current.fold_write_bytes += io.1;
            }
            let stop = match &outcome {
                Ok(Step::ReplayPublished | Step::ReplaySkipped) => false,
                Ok(Step::Maintenance(MaintenanceOutcome::Merged { .. })) => {
                    current.merges += 1;
                    false
                }
                Ok(Step::Maintenance(MaintenanceOutcome::Folded { .. })) => {
                    current.folds += 1;
                    false
                }
                Ok(Step::Maintenance(MaintenanceOutcome::Stale)) => {
                    current.stale += 1;
                    false
                }
                Ok(Step::Maintenance(MaintenanceOutcome::Idle)) => true,
                Err(error) => {
                    current.errors += 1;
                    current.last_error = Some(error.to_string());
                    true
                }
            };
            drop(current);
            // Wake writers waiting for capacity after every step.
            capacity.advance();
            if outcome.is_err() && store.read().is_err() {
                // A fenced store cannot make progress; stop and wake all.
                let mut state = capacity.lock();
                state.worker = false;
                capacity.changed.notify_all();
                return;
            }
            if stop && !was_replay {
                break;
            }
        }
    }
}

impl CheckpointStore {
    /// Experimental: starts one background maintenance worker for a store
    /// opened with deltas. Each published run requests maintenance; writers
    /// refused by a full chain wait up to the configured time for it.
    #[doc(hidden)]
    pub fn start_delta_maintenance_worker(store: &Arc<Self>) -> io::Result<DeltaMaintenanceWorker> {
        Self::start_worker(store, false)
    }

    /// Diagnostic opt-in for earlier publication with concurrent suffix replay.
    #[doc(hidden)]
    pub fn start_delta_maintenance_worker_with_replay(
        store: &Arc<Self>,
    ) -> io::Result<DeltaMaintenanceWorker> {
        Self::start_worker(store, true)
    }

    fn start_worker(store: &Arc<Self>, replay: bool) -> io::Result<DeltaMaintenanceWorker> {
        if !store.delta_mode {
            return Err(io::Error::new(
                io::ErrorKind::Unsupported,
                "delta runs need open_managed_with_deltas",
            ));
        }
        {
            let mut state = store.delta_capacity.lock();
            if state.worker {
                return Err(io::Error::new(
                    io::ErrorKind::AlreadyExists,
                    "a delta maintenance worker is already running",
                ));
            }
            state.worker = true;
            state.replay_enabled = replay;
            state.replay_requested = false;
            state.stopping = false;
            state.requested = true;
        }
        let status = Arc::new(Mutex::new(DeltaWorkerStatus::default()));
        let thread = {
            let store = Arc::clone(store);
            let status = Arc::clone(&status);
            std::thread::Builder::new()
                .name("emda-delta-maintenance".into())
                .spawn(move || worker_loop(store, status))
        };
        match thread {
            Ok(thread) => Ok(DeltaMaintenanceWorker {
                store: Arc::clone(store),
                status,
                thread: Some(thread),
            }),
            Err(error) => {
                store.delta_capacity.lock().worker = false;
                Err(error)
            }
        }
    }

    /// Experimental: how long a writer refused by a full delta chain waits
    /// for maintenance before returning the refusal.
    #[doc(hidden)]
    pub fn set_delta_write_wait(&self, wait: Duration) {
        *self
            .delta_capacity
            .write_wait
            .lock()
            .unwrap_or_else(|poison| poison.into_inner()) = Some(wait);
    }

    // Runs `operation`, retrying after maintenance progress while a full
    // delta chain refuses it, until the configured wait has passed. Every
    // refusal happens before anything is appended, and no lock is held
    // while waiting.
    pub(super) fn with_delta_capacity<T>(
        &self,
        mut operation: impl FnMut() -> io::Result<T>,
    ) -> io::Result<T> {
        if !self.delta_mode {
            return operation();
        }
        let deadline = Instant::now() + self.delta_write_wait();
        loop {
            let seen = self.delta_capacity.generation();
            match operation() {
                Err(error) if is_chain_full(&error) => {
                    if !self.delta_capacity.wait_for_progress(seen, deadline) {
                        return Err(error);
                    }
                }
                other => return other,
            }
        }
    }
}

#[cfg(test)]
mod tests;

/// Bounds a maintenance step checks before it stages anything.
pub(crate) const MAX_MAINTENANCE_FDS: usize = 64;
pub(crate) const MAX_MAINTENANCE_RAM: u64 = 32 * 1024 * 1024;
// Free space kept beyond a step's output for the log and the manifest.
const DISK_HEADROOM: u64 = 4 * 1024 * 1024;

impl CheckpointStore {
    /// Checks one maintenance step's open files, memory and scratch disk
    /// before staging: `inputs` files read at once, each decoding one block,
    /// and at most `output_bytes` written next to the inputs, which stay on
    /// disk until the new manifest is durable.
    pub(super) fn admit_maintenance(&self, inputs: usize, output_bytes: u64) -> io::Result<()> {
        self.admit_maintenance_with_workspace(inputs, output_bytes, 0)
    }

    pub(super) fn admit_maintenance_with_workspace(
        &self,
        inputs: usize,
        output_bytes: u64,
        workspace: u64,
    ) -> io::Result<()> {
        let refuse = |message: String| io::Error::new(io::ErrorKind::StorageFull, message);
        if inputs + 3 > MAX_MAINTENANCE_FDS {
            return Err(refuse(format!(
                "maintenance would open {} files; the limit is {MAX_MAINTENANCE_FDS}",
                inputs + 3
            )));
        }
        let ram = (inputs as u64 + 2) * (super::delta_blocks::MAX_BLOCK as u64 * 2)
            + super::delta_store::MAX_RUN_DIRECTORY_BYTES;
        let ram = ram.saturating_add(workspace);
        if ram > MAX_MAINTENANCE_RAM {
            return Err(refuse(format!(
                "maintenance needs {ram} bytes of memory; the limit is {MAX_MAINTENANCE_RAM}"
            )));
        }
        let stat = rustix::fs::statvfs(&self.path)?;
        let available = stat.f_bavail.saturating_mul(stat.f_frsize);
        let needed = output_bytes.saturating_add(DISK_HEADROOM);
        if needed > available {
            return Err(refuse(format!(
                "maintenance needs {needed} bytes of disk; {available} are available"
            )));
        }
        Ok(())
    }
}

impl CheckpointStore {
    /// As [`Self::with_delta_capacity`] for the structured mutation methods:
    /// only a refusal classified as not submitted, caused by a full delta
    /// chain, is waited on and retried, each attempt with its own tracker.
    pub(super) fn with_delta_capacity_detailed<T>(
        &self,
        operation: impl FnMut() -> Result<T, crate::MutationFailure>,
    ) -> Result<T, crate::MutationFailure> {
        self.with_delta_capacity_detailed_until(None, operation)
    }

    /// As [`Self::with_delta_capacity_detailed`], never waiting past
    /// `deadline`.
    pub(super) fn with_delta_capacity_detailed_until<T>(
        &self,
        deadline: Option<Instant>,
        mut operation: impl FnMut() -> Result<T, crate::MutationFailure>,
    ) -> Result<T, crate::MutationFailure> {
        if !self.delta_mode {
            return operation();
        }
        let wait_until = Instant::now() + self.delta_write_wait();
        let deadline = deadline.map_or(wait_until, |deadline| deadline.min(wait_until));
        loop {
            let seen = self.delta_capacity.generation();
            match operation() {
                Err(crate::MutationFailure::Rejected(error)) if is_chain_full(&error) => {
                    if !self.delta_capacity.wait_for_progress(seen, deadline) {
                        return Err(crate::MutationFailure::Rejected(error));
                    }
                }
                other => return other,
            }
        }
    }

    pub(super) fn delta_write_wait(&self) -> Duration {
        self.delta_capacity
            .write_wait
            .lock()
            .unwrap_or_else(|poison| poison.into_inner())
            .unwrap_or(Duration::from_secs(30))
    }

    /// Before a transaction callback runs: while the delta chain is full and
    /// the overlay is three-quarters used, wait without any lock for
    /// maintenance progress until `deadline` (or the configured writer
    /// wait). The callback is never run twice; a commit refused later by a
    /// full chain is returned as not submitted.
    pub(super) fn wait_for_delta_room(&self, deadline: Option<Instant>) -> io::Result<()> {
        if !self.delta_mode {
            return Ok(());
        }
        let wait_until = Instant::now() + self.delta_write_wait();
        let deadline = deadline.map_or(wait_until, |deadline| deadline.min(wait_until));
        loop {
            let seen = self.delta_capacity.generation();
            let crowded = {
                let state = self.read()?;
                state.view.deltas.len() >= super::delta_store::MAX_CHAIN_RUNS
                    && (state.view.overlay.len() * 4 >= self.max_tail_keys * 3
                        || state.view.tail_bytes * 4 >= self.max_tail_bytes * 3)
            };
            if !crowded {
                return Ok(());
            }
            self.delta_capacity.request();
            if !self.delta_capacity.wait_for_progress(seen, deadline) {
                // Let the callback run; a commit that still does not fit is
                // refused before anything is appended.
                return Ok(());
            }
        }
    }
}
