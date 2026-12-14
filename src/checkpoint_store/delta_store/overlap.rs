//! Speculative verification of a committed suffix. Only the worker opts in.
//! The writer gate still protects admission, final replay and publication.
use super::*;

pub(super) struct Prepared {
    middle: u64,
    digest: Sha256,
    slots: Vec<Slot>,
}

impl Prepared {
    pub(super) fn finish(
        mut self,
        log: &Log,
        boundary: u64,
        overlay: &Changes,
        limit: usize,
    ) -> io::Result<Sha256> {
        Slot::advance(&mut self.slots, overlay, limit)?;
        Slot::check(
            &mut self.slots,
            log,
            self.middle,
            boundary,
            &mut self.digest,
            |_| Ok(()),
        )?;
        Ok(self.digest)
    }
}

impl CheckpointStore {
    pub(in crate::checkpoint_store) fn overlap(
        &self,
        cancelled: impl Fn() -> bool,
        after_capture: impl FnOnce(),
    ) -> io::Result<bool> {
        let state = self.write()?;
        if cancelled()
            || state.view.tail_bytes < super::super::delta_worker::REPLAY_THRESHOLD
            || state.view.deltas.len() >= MAX_CHAIN_RUNS
            || self.max_tail_bytes > 64 << 20
            || self.max_tail_keys > 16_384
            || self.max_tail_key_bytes > 4 << 20
        {
            return Ok(false);
        }
        let start = state.view.suffix_start();
        let middle = self.log.len()?;
        if middle.checked_sub(start) != Some(state.view.tail_bytes) {
            return Err(record::invalid_data("checkpoint suffix length changed"));
        }
        let id = self.log.id();
        let Some(mut digest) = state
            .prefix_hash
            .as_ref()
            .filter(|p| p.log_id == id && p.boundary == start)
            .map(|p| p.hasher.clone())
        else {
            // Only foreground work may rebuild and authenticate a missing
            // prefix. Speculative replay stays bounded by the tail limit.
            return Ok(false);
        };
        let bound = Self::publication_bound(&state);
        // Slots pin individual keys, never the overlay tree. Allow Arc headers
        // in addition to the retained key payload and fixed slot allocation.
        let workspace = self.max_tail_key_bytes
            + self.max_tail_keys * (std::mem::size_of::<Slot>() + 2 * std::mem::size_of::<usize>());
        self.admit_maintenance_with_workspace(1, bound, workspace as u64)?;
        // Writers must not compete with a speculative reservation. Re-admit
        // using the final overlay under the gate in publish_delta_inner.
        drop(self.reserve_delta_quota(bound, (ReserveUse::Run, self.fold_files_of(&state)))?);
        self.log.verify_witness()?;
        let selection = state.selection.clone();
        let generation = state.log_generation;
        let mut slots = Slot::capture(&state.view.overlay, self.max_tail_keys)?;
        drop(state);
        after_capture();
        if cancelled() {
            return Ok(false);
        }

        // Poll outside the writer gate, amortizing the worker mutex over
        // small operations. A batch is authenticated before its first
        // callback, so this cannot interrupt I/O or a single large record.
        let mut bytes = 0;
        let mut operations = 0;
        let mut stopped = false;
        let replay = Slot::check(&mut slots, &self.log, start, middle, &mut digest, |loc| {
            bytes += loc.map_or(0, ValueLocation::length);
            operations += 1;
            if bytes >= 1 << 20 || operations >= 256 {
                bytes = 0;
                operations = 0;
                if cancelled() {
                    stopped = true;
                    return Err(io::ErrorKind::Interrupted.into());
                }
            }
            Ok(())
        });
        // Only our own cancellation is a skip. Propagate real log errors,
        // including Interrupted, even if shutdown was requested meanwhile.
        if stopped {
            return Ok(false);
        }
        replay?;
        if cancelled() {
            return Ok(false);
        }
        let mut state = self.write()?;
        if cancelled()
            || state.log_generation != generation
            || self.log.id() != id
            || state.selection != selection
            || state.view.suffix_start() != start
            || self.log.len()? < middle
        {
            return Ok(false);
        }
        let prepared = Prepared {
            middle,
            digest,
            slots,
        };
        self.fence_uncertain(&mut state, |store, state| {
            store.publish_delta_inner(state, Some(prepared), no_hooks(), |_| {})
        })?;
        Ok(true)
    }
}

// The last operation for each key must reproduce the exact location or
// tombstone. An unexpected key or a missing final operation fails closed.
struct Slot {
    key: Arc<[u8]>,
    expected: Option<ValueLocation>,
    matched: bool,
}
const _: () = assert!(std::mem::size_of::<Slot>() <= 40);
fn mismatch() -> io::Error {
    record::invalid_data("checkpoint overlay does not match verified suffix")
}

impl Slot {
    fn capture(overlay: &Changes, limit: usize) -> io::Result<Vec<Self>> {
        if limit > 16_384 || overlay.len() > limit {
            return Err(mismatch());
        }
        let mut slots = Vec::new();
        slots
            .try_reserve_exact(limit)
            .map_err(|_| io::Error::other("slot reservation failed"))?;
        slots.extend(overlay.iter().map(|(k, v)| Self {
            key: k.clone(),
            expected: *v,
            matched: false,
        }));
        Ok(slots)
    }

    fn check(
        slots: &mut [Self],
        log: &Log,
        start: u64,
        end: u64,
        digest: &mut Sha256,
        mut checkpoint: impl FnMut(Option<ValueLocation>) -> io::Result<()>,
    ) -> io::Result<()> {
        let mut next = 0;
        log.visit_records_with_digest(start, end, end, digest, |key, loc| {
            let i = if slots
                .get(next)
                .is_some_and(|s: &Slot| s.key.as_ref() == key.as_ref())
            {
                next
            } else {
                slots
                    .binary_search_by(|s| s.key.as_ref().cmp(key.as_ref()))
                    .map_err(|_| mismatch())?
            };
            slots[i].matched = slots[i].expected == loc;
            next = i + 1;
            checkpoint(loc)
        })?;
        if slots.iter().all(|s| s.matched) {
            Ok(())
        } else {
            Err(mismatch())
        }
    }

    // Every original key must remain in the overlay, even when deleted.
    // Grow backwards so no unread slot can be overwritten.
    fn advance(slots: &mut Vec<Self>, overlay: &Changes, limit: usize) -> io::Result<()> {
        let mut left = slots.len();
        if overlay.len() < left || overlay.len() > limit || overlay.len() > slots.capacity() {
            return Err(mismatch());
        }
        slots.resize_with(overlay.len(), || Self {
            key: overlay.first_key_value().unwrap().0.clone(),
            expected: None,
            matched: false,
        });
        for (i, (key, v)) in overlay.iter().enumerate().rev() {
            if left > i + 1 {
                return Err(mismatch());
            }
            let matched = if left > 0 && slots[left - 1].key == *key {
                left -= 1;
                slots[left].matched && slots[left].expected == *v
            } else {
                false
            };
            slots[i] = Self {
                key: key.clone(),
                expected: *v,
                matched,
            };
        }
        if left == 0 { Ok(()) } else { Err(mismatch()) }
    }
}

#[test]
fn overlap_slots_model() {
    let key = |i: u32| Arc::<[u8]>::from(vec![0, 255, i as u8, 0]);
    for mask in 0u32..256 {
        let mut before = Changes::new();
        for i in 0..8 {
            if (mask >> i) & 1 != 0 {
                before.insert(
                    key(i),
                    if i % 2 == 0 {
                        None
                    } else {
                        Some(ValueLocation::new(31 + i as u64, 0, i))
                    },
                );
            }
        }
        let mut after = before.clone();
        for i in 0..8 {
            if i % 3 == 0 || !before.contains_key(&key(i)) {
                after.insert(
                    key(i),
                    if i % 2 == 1 {
                        None
                    } else {
                        Some(ValueLocation::new(68 + i as u64, 1, 1))
                    },
                );
            }
        }
        let mut slots = Slot::capture(&before, 8).unwrap();
        for s in &mut slots {
            s.matched = true;
        }
        let original = slots.as_ptr();
        Slot::advance(&mut slots, &after, 8).unwrap();
        assert_eq!(original, slots.as_ptr());
        for (s, (k, v)) in slots.iter().zip(&after) {
            assert_eq!(
                (&s.key, &s.expected, s.matched),
                (k, v, before.get(k) == Some(v))
            );
        }
        after.insert(key(9), None);
        assert!(Slot::advance(&mut slots, &after, 8).is_err());
        assert!(Slot::capture(&after, 8).is_err());
        if let Some((k, _)) = before.first_key_value() {
            let mut slots = Slot::capture(&before, 9).unwrap();
            after.remove(k);
            assert!(Slot::advance(&mut slots, &after, 9).is_err());
        }
    }
    assert!(Slot::capture(&Changes::new(), 16385).is_err());
}
