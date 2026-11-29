use super::{Entry, State, Store};
use std::collections::BTreeMap;
use std::io;

#[derive(Clone, Copy)]
pub(super) struct KeyUsage {
    count: usize,
    bytes: usize,
}

impl State {
    pub(super) fn project_key_usage(
        &self,
        store: &Store,
        entry: &Entry,
    ) -> io::Result<Option<KeyUsage>> {
        let (max_count, max_bytes) = (store.max_live_keys, store.max_live_key_bytes);
        if max_count.is_none() && max_bytes.is_none() {
            return Ok(None);
        }
        let index = store.read()?;
        let mut usage = self.projected_keys.unwrap_or(KeyUsage {
            count: index.index.len(),
            bytes: index.index_key_bytes,
        });
        // The queue's latest state overrides the published index for any
        // changed key, including while the leader is publishing its group.
        // Simulate the new record privately and check every child in order.
        let mut changed = BTreeMap::new();
        let multiple = entry.pending_keys.len() > 1;
        for (key, present) in entry.key_changes() {
            let previous = changed
                .get(key)
                .copied()
                .or_else(|| self.pending.get(key).map(|pending| pending.present))
                .unwrap_or_else(|| index.index.contains_key(key));
            if previous == present {
                continue;
            }
            if present {
                usage.count = usage
                    .count
                    .checked_add(1)
                    .filter(|&count| max_count.is_none_or(|max| count <= max))
                    .ok_or_else(|| {
                        io::Error::other("configured live key limit would be exceeded")
                    })?;
                usage.bytes = usage
                    .bytes
                    .checked_add(key.len())
                    .filter(|&bytes| max_bytes.is_none_or(|max| bytes <= max))
                    .ok_or_else(|| {
                        io::Error::other("configured live key byte limit would be exceeded")
                    })?;
            } else {
                usage.count = usage
                    .count
                    .checked_sub(1)
                    .ok_or_else(|| io::Error::other("live key count is inconsistent"))?;
                usage.bytes = usage
                    .bytes
                    .checked_sub(key.len())
                    .ok_or_else(|| io::Error::other("live key byte accounting is inconsistent"))?;
            }
            if multiple {
                changed.insert(key, present);
            }
        }
        Ok(Some(usage))
    }
}
