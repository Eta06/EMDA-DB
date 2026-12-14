//! Experimental opt-in group commit for independent point writes of a
//! delta-mode store (`write_point_detailed_until`).
//!
//! Callers queue their put or delete in FIFO order. One caller at a time
//! leads: under the writer gate it admits queued records one by one against
//! the same limits as a single commit (suffix bytes, operations and keys,
//! log limit, byte quota, disk budget, deadline), appends the admitted
//! records with the unchanged record format in queue order, synchronizes
//! the log and witness once, and only then publishes every index update and
//! acknowledges each caller. Repeated keys keep queue order; the last wins.
//!
//! A record that would need maintenance (publishing the overlay as a run)
//! or is refused ends the group: the records admitted before it are
//! committed first, then it is committed alone through the ordinary path,
//! which publishes, refuses or waits as a single commit would. Records whose
//! deadline passes before the append are refused, not appended. A failed
//! append or sync leaves every record of the group with an unknown outcome
//! and poisons the store; nothing is retried. Grouping is not a multi-key
//! transaction: after a crash any prefix of an unacknowledged group may be
//! durable.
use super::*;
use std::collections::{HashSet, VecDeque};
use std::sync::{Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// Records appended with one synchronization.
const MAX_GROUP_RECORDS: usize = 64;
/// Queued and in-flight records and their encoded bytes; owned copies of
/// keys and values, plus one encoded group, are held for them.
const MAX_QUEUED_RECORDS: usize = 1024;
const MAX_QUEUED_BYTES: usize = 4 << 20;

/// Experimental `EMDA_PROBE_GROUP_QUEUE_BYTES` (64 KiB to 4 MiB) lowers the
/// queued byte budget.
fn queued_bytes_limit() -> usize {
    static LIMIT: std::sync::OnceLock<usize> = std::sync::OnceLock::new();
    *LIMIT.get_or_init(|| {
        std::env::var("EMDA_PROBE_GROUP_QUEUE_BYTES")
            .ok()
            .and_then(|value| value.parse().ok())
            .filter(|bytes| (64 << 10..=MAX_QUEUED_BYTES).contains(bytes))
            .unwrap_or(MAX_QUEUED_BYTES)
    })
}
const RECHECK: Duration = Duration::from_millis(10);

type Outcome = Result<(), crate::MutationFailure>;

pub(crate) struct Request {
    operation: Operation,
    key: Vec<u8>,
    value: Vec<u8>,
    deadline: Instant,
    length: usize,
    // Set when a group admitted it but could not charge the budgets; it is
    // then committed alone, so the leader always makes progress.
    alone: AtomicBool,
    result: Mutex<Option<Outcome>>,
}

impl Request {
    fn finish(&self, outcome: Outcome) {
        let mut result = self.result.lock().unwrap_or_else(|p| p.into_inner());
        if result.is_none() {
            *result = Some(outcome);
        }
    }

    fn take(&self) -> Option<Outcome> {
        self.result.lock().unwrap_or_else(|p| p.into_inner()).take()
    }
}

#[derive(Default)]
pub(crate) struct Queue {
    pub(crate) entries: VecDeque<Arc<Request>>,
    // Queued and led records, released when their leadership ends.
    pub(crate) records: usize,
    pub(crate) bytes: usize,
    pub(crate) leader: bool,
}

/// Counters for the experimental group commit.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
#[doc(hidden)]
pub struct DeltaGroupCommitStatus {
    pub enabled: bool,
    /// Group appends, each followed by one log and witness synchronization.
    pub group_syncs: u64,
    pub grouped_records: u64,
    pub largest_group: u64,
    /// Records committed alone through the ordinary path (maintenance,
    /// refusal or a record too large for the queue).
    pub single_commits: u64,
    /// Records refused before submission by the group path.
    pub refused: u64,
    /// Writers that waited for queue room, and those refused after waiting.
    pub queue_waits: u64,
    pub queue_rejections: u64,
    /// Group append or sync failures (every record's outcome unknown).
    pub failed_groups: u64,
}

#[cfg(test)]
pub(crate) type AppendHook = Box<dyn Fn(usize) -> io::Result<()> + Send + Sync>;

#[derive(Default)]
pub(crate) struct Group {
    enabled: AtomicBool,
    queue: Mutex<Queue>,
    changed: Condvar,
    status: Mutex<DeltaGroupCommitStatus>,
    #[cfg(test)]
    pub(crate) before_append: Mutex<Option<AppendHook>>,
}

impl Group {
    pub(crate) fn lock(&self) -> MutexGuard<'_, Queue> {
        self.queue.lock().unwrap_or_else(|p| p.into_inner())
    }

    fn count(&self, update: impl FnOnce(&mut DeltaGroupCommitStatus)) {
        update(&mut self.status.lock().unwrap_or_else(|p| p.into_inner()));
    }
}

fn timed_out() -> io::Error {
    io::Error::new(
        io::ErrorKind::TimedOut,
        "point write deadline expired before submission",
    )
}

fn copy(error: &io::Error) -> io::Error {
    io::Error::new(error.kind(), error.to_string())
}

// Ends a leadership: any record left without an outcome (a panic) has an
// unknown one, queue room is released and the next leader is woken.
struct Leadership<'a> {
    group: &'a Group,
    requests: Vec<Arc<Request>>,
}

impl Drop for Leadership<'_> {
    fn drop(&mut self) {
        for request in &self.requests {
            request.finish(Err(crate::MutationFailure::OutcomeUnknown(
                io::Error::other("group commit leader stopped before completing"),
            )));
        }
        let mut queue = self.group.lock();
        queue.records -= self.requests.len();
        queue.bytes -= self.requests.iter().map(|r| r.length).sum::<usize>();
        queue.leader = false;
        drop(queue);
        self.group.changed.notify_all();
    }
}

struct Admitted {
    request: Arc<Request>,
    new_key: bool,
}

impl CheckpointStore {
    /// Experimental: groups independent point writes of a delta-mode store
    /// (`write_point_detailed_until`) into one append and synchronization.
    #[doc(hidden)]
    pub fn set_delta_group_commit(&self, enabled: bool) -> io::Result<()> {
        if !self.delta_mode {
            return Err(io::Error::new(
                io::ErrorKind::Unsupported,
                "group commit needs open_managed_with_deltas",
            ));
        }
        self.delta_capacity
            .group
            .enabled
            .store(enabled, Ordering::Release);
        Ok(())
    }

    /// Experimental: group commit counters.
    #[doc(hidden)]
    pub fn delta_group_commit_status(&self) -> DeltaGroupCommitStatus {
        let group = &self.delta_capacity.group;
        let mut status = *group.status.lock().unwrap_or_else(|p| p.into_inner());
        status.enabled = group.enabled.load(Ordering::Acquire);
        status
    }

    /// Commits a validated point write through the group, or returns `None`
    /// when group commit is off or the record is too large for the queue.
    pub(in crate::checkpoint_store) fn group_point_write(
        &self,
        operation: Operation,
        key: &[u8],
        value: &[u8],
        deadline: Instant,
    ) -> Option<Outcome> {
        let group = &self.delta_capacity.group;
        let length = HEADER_SIZE + key.len() + value.len() + CHECKSUM_SIZE;
        let max_bytes = queued_bytes_limit();
        if !self.delta_mode || !group.enabled.load(Ordering::Acquire) || length > max_bytes {
            return None;
        }
        let mut queue = group.lock();
        let mut waited = false;
        while queue.records >= MAX_QUEUED_RECORDS || queue.bytes + length > max_bytes {
            if !waited {
                waited = true;
                group.count(|s| s.queue_waits += 1);
            }
            let now = Instant::now();
            if now >= deadline {
                drop(queue);
                group.count(|s| s.queue_rejections += 1);
                return Some(Err(crate::MutationFailure::Rejected(io::Error::new(
                    io::ErrorKind::TimedOut,
                    "group commit queue stayed full until the deadline",
                ))));
            }
            queue = group
                .changed
                .wait_timeout(queue, (deadline - now).min(RECHECK))
                .unwrap_or_else(|p| p.into_inner())
                .0;
        }
        let request = Arc::new(Request {
            operation,
            key: key.to_vec(),
            value: value.to_vec(),
            deadline,
            length,
            alone: AtomicBool::new(false),
            result: Mutex::new(None),
        });
        queue.records += 1;
        queue.bytes += length;
        queue.entries.push_back(Arc::clone(&request));
        loop {
            if let Some(outcome) = request.take() {
                return Some(outcome);
            }
            if !queue.leader {
                queue.leader = true;
                let count = queue.entries.len().min(MAX_GROUP_RECORDS);
                let led: VecDeque<_> = queue.entries.drain(..count).collect();
                drop(queue);
                self.lead(led);
                queue = group.lock();
                continue;
            }
            queue = group
                .changed
                .wait_timeout(queue, RECHECK)
                .unwrap_or_else(|p| p.into_inner())
                .0;
        }
    }

    fn lead(&self, mut pending: VecDeque<Arc<Request>>) {
        let _leadership = Leadership {
            group: &self.delta_capacity.group,
            requests: pending.iter().cloned().collect(),
        };
        while !pending.is_empty() {
            let started = Instant::now();
            let before = pending.len();
            match self.write() {
                Ok(state) => {
                    let gate = started.elapsed();
                    self.commit_group(state, &mut pending);
                    let total = started.elapsed();
                    if super::super::delta_worker::timeline() && total >= Duration::from_millis(20)
                    {
                        eprintln!(
                            "DELTA_TIMELINE group end_unix_ms={} ms={} gate_ms={} completed={}",
                            super::super::delta_worker::unix_ms(),
                            total.as_millis(),
                            gate.as_millis(),
                            before - pending.len()
                        );
                    }
                }
                Err(error) => {
                    for request in pending.drain(..) {
                        request.finish(Err(crate::MutationFailure::Rejected(copy(&error))));
                    }
                }
            }
        }
    }

    // One ordinary commit, exactly as write_point_detailed_until makes it.
    fn commit_alone(&self, state: StateWrite<'_>, request: &Request) {
        self.delta_capacity.group.count(|s| s.single_commits += 1);
        let outcome = crate::transaction_outcome::mutation(|tracker| {
            match self.commit_until(
                state,
                Mutation::Single(request.operation, &request.key, &request.value),
                crate::cancellation::CommitControl {
                    deadline: Some(request.deadline),
                    cancellation: None,
                    tracker: Some(tracker),
                },
            ) {
                Ok(()) => Ok(()),
                Err(crate::TimedTransactionError::Operation(error)) => Err(error),
                Err(crate::TimedTransactionError::DeadlineExceeded) => Err(timed_out()),
            }
        });
        request.finish(outcome);
    }

    // Commits the longest admissible prefix of `pending` (at least one
    // record unless all have expired), removing what it completes.
    fn commit_group(&self, state: StateWrite<'_>, pending: &mut VecDeque<Arc<Request>>) {
        let group = &self.delta_capacity.group;
        let refuse = |request: Arc<Request>, error: io::Error| {
            group.count(|s| s.refused += 1);
            request.finish(Err(crate::MutationFailure::Rejected(error)));
        };
        let Some(start) = state.view.suffix_start().checked_add(state.view.tail_bytes) else {
            let request = pending.pop_front().expect("pending is not empty");
            return self.commit_alone(state, &request);
        };
        let budget = match self.disk_budget() {
            Ok(budget) => budget,
            Err(error) => {
                let request = pending.pop_front().expect("pending is not empty");
                return refuse(request, error);
            }
        };
        let fold_files = self.fold_files_of(&state);
        use super::super::delta_quota::{LiveChange, LiveSize};
        let mut growth = LiveChange::default();
        let lookup = self.reserve_lookup();
        // Each key's last write in this group: its put contribution, or
        // `None` for a tombstone. A later write of the key replaces it.
        let mut last_write: std::collections::HashMap<Vec<u8>, Option<LiveSize>> =
            std::collections::HashMap::new();
        let mut admitted: Vec<Admitted> = Vec::new();
        let mut new_keys: HashSet<Vec<u8>> = HashSet::new();
        let (mut end, mut tail_bytes, mut tail_operations, mut key_bytes) = (
            start,
            state.view.tail_bytes,
            state.view.tail_operations,
            state.overlay_key_bytes,
        );
        let now = Instant::now();
        while let Some(request) = pending.front() {
            if admitted.len() == MAX_GROUP_RECORDS {
                break;
            }
            if now >= request.deadline {
                let request = pending.pop_front().expect("front exists");
                refuse(request, timed_out());
                continue;
            }
            // Conservative: anything a single commit would refuse, publish
            // or roll over for is left to the ordinary path.
            let fits = (|| {
                if request.alone.load(Ordering::Relaxed) {
                    return None;
                }
                state.generation.checked_add(admitted.len() as u64 + 1)?;
                let next = end.checked_add(request.length as u64)?;
                if self.max_log_bytes.is_some_and(|max| next > max) {
                    return None;
                }
                let (bytes, operations) = self
                    .admit_suffix_length(tail_bytes, tail_operations, request.length, 1)
                    .ok()?;
                let new_key = !state.view.overlay.contains_key(&request.key[..])
                    && !new_keys.contains(&request.key);
                let keys = if new_key {
                    if state.view.overlay.len() + new_keys.len() + 1 > self.max_tail_keys {
                        return None;
                    }
                    key_bytes
                        .checked_add(request.key.len())
                        .filter(|total| *total <= self.max_tail_key_bytes)?
                } else {
                    key_bytes
                };
                let added = if request.operation == Operation::Put {
                    LiveSize::put(request.key.len(), request.value.len())
                } else {
                    LiveSize::default()
                };
                let prior = match last_write.get(&request.key) {
                    Some(previous) => Some(previous.is_none()),
                    None => state
                        .view
                        .overlay
                        .get(&request.key[..])
                        .map(Option::is_none),
                };
                let released = match last_write.get(&request.key) {
                    // Written earlier in this group: that version is replaced.
                    Some(previous) => previous.unwrap_or_default(),
                    None if lookup => match state.view.location(&request.key) {
                        Ok(Some(old)) => {
                            LiveSize::replaced(request.key.len(), old.length(), prior.is_some())
                        }
                        _ => LiveSize::default(),
                    },
                    None => match state.view.overlay.get(&request.key[..]) {
                        Some(Some(old)) => LiveSize::put(request.key.len(), old.length()),
                        _ => LiveSize::default(),
                    },
                };
                let grown = growth
                    .then(LiveChange {
                        added,
                        released,
                        ..LiveChange::default()
                    })
                    .then(LiveChange::tombstone(
                        request.operation == Operation::Delete,
                        &request.key,
                        prior,
                    ));
                self.admit_delta_append(next, grown, fold_files).ok()?;
                if let Some(budget) = &budget {
                    budget.check_log(next).ok()?;
                }
                Some((next, bytes, operations, keys, new_key, grown, added))
            })();
            match fits {
                Some((next, bytes, operations, keys, new_key, grown, added)) => {
                    growth = grown;
                    (end, tail_bytes, tail_operations, key_bytes) = (next, bytes, operations, keys);
                    let request = pending.pop_front().expect("front exists");
                    if new_key {
                        new_keys.insert(request.key.clone());
                    }
                    last_write.insert(
                        request.key.clone(),
                        (request.operation == Operation::Put).then_some(added),
                    );
                    admitted.push(Admitted { request, new_key });
                }
                None if admitted.is_empty() => {
                    let request = pending.pop_front().expect("front exists");
                    return self.commit_alone(state, &request);
                }
                None => break,
            }
        }
        drop(new_keys);
        if admitted.is_empty() {
            return;
        }
        // Readers keep the published view while this group is encoded,
        // appended and synchronized; the writer gate stays held.
        let next_overlay = (Arc::strong_count(&state.view.overlay) > 1)
            .then(|| Arc::new(state.view.overlay.as_ref().clone()));
        let generation = state.generation;
        let StateWrite { state, _writer } = state;
        drop(state);
        let mut encoded = Vec::new();
        let mut locations = Vec::new();
        let reserved = encoded
            .try_reserve_exact((end - start) as usize)
            .and_then(|()| locations.try_reserve_exact(admitted.len()));
        let encoding = reserved
            .map_err(|_| io::Error::other("group commit allocation failed"))
            .and_then(|()| {
                for Admitted { request, .. } in &admitted {
                    let offset = start + encoded.len() as u64;
                    encoded.extend_from_slice(&record::encode(
                        request.operation,
                        &request.key,
                        &request.value,
                    )?);
                    locations.push((request.operation == Operation::Put).then(|| {
                        ValueLocation::new(
                            offset + (HEADER_SIZE + request.key.len()) as u64,
                            request.value.len(),
                            crc32fast::hash(&request.value),
                        )
                    }));
                }
                Ok(())
            });
        if let Err(error) = encoding {
            for Admitted { request, .. } in admitted {
                refuse(request, copy(&error));
            }
            return;
        }
        debug_assert_eq!(encoded.len() as u64, end - start);
        // The deadline is checked again just before the append. An expired
        // record is refused; the others are admitted again without it.
        let now = Instant::now();
        let after_budget = || -> io::Result<()> {
            self.admit_delta_append(end, growth, fold_files)?;
            if let Some(budget) = &budget {
                budget.admit_log(end)?;
            }
            Ok(())
        };
        let expired = admitted.iter().any(|a| now >= a.request.deadline);
        if expired || after_budget().is_err() {
            if !expired {
                admitted[0].request.alone.store(true, Ordering::Relaxed);
            }
            for Admitted { request, .. } in admitted.into_iter().rev() {
                if now >= request.deadline {
                    refuse(request, timed_out());
                } else {
                    pending.push_front(request);
                }
            }
            return;
        }
        // Past this point every record of the group may be appended.
        let mut append = PendingAppend {
            failed: &self.append_failed,
            published: false,
        };
        #[cfg(test)]
        let injected = group
            .before_append
            .lock()
            .unwrap()
            .as_ref()
            .map_or(Ok(()), |hook| hook(admitted.len()));
        #[cfg(not(test))]
        let injected = Ok(());
        let written = injected
            .and_then(|()| self.log.append_checkpoint_record(start, &encoded))
            .and_then(|()| self.log.sync_data());
        drop(encoded);
        if let Err(error) = written {
            group.count(|s| s.failed_groups += 1);
            for Admitted { request, .. } in admitted {
                request.finish(Err(crate::MutationFailure::OutcomeUnknown(copy(&error))));
            }
            return;
        }
        group.count(|s| {
            s.group_syncs += 1;
            s.grouped_records += admitted.len() as u64;
            s.largest_group = s.largest_group.max(admitted.len() as u64);
        });
        let Ok(mut state) = self.state.write() else {
            for Admitted { request, .. } in admitted {
                request.finish(Err(crate::MutationFailure::OutcomeUnknown(uncertain())));
            }
            return;
        };
        if let Some(overlay) = next_overlay {
            state.view.overlay = overlay;
        }
        let overlay = Arc::make_mut(&mut state.view.overlay);
        for (Admitted { request, new_key }, location) in admitted.iter().zip(locations) {
            match overlay.get_mut(&request.key[..]) {
                Some(existing) => *existing = location,
                None => {
                    debug_assert!(new_key);
                    overlay.insert(Arc::<[u8]>::from(&request.key[..]), location);
                }
            }
        }
        let previous_tail = state.view.tail_bytes;
        state.view.tail_bytes = tail_bytes;
        state.view.tail_operations = tail_operations;
        state.overlay_key_bytes = key_bytes;
        state.generation = generation + admitted.len() as u64;
        append.published = true;
        drop(state);
        self.record_live_growth(growth);
        self.delta_capacity
            .request_replay(previous_tail, tail_bytes);
        for Admitted { request, .. } in admitted {
            request.finish(Ok(()));
        }
    }
}

#[cfg(test)]
mod tests;
