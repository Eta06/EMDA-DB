//! Keys-only, prefix-bounded pages shared by both storage engines.
use super::RecoveredCheckpointView;
use crate::record;
use std::io;
use std::ops::ControlFlow;

/// Largest key page: 256 keys plus one to tell whether more remain.
const MAX_KEY_SCAN_ENTRIES: usize = 257;

pub(crate) fn validate(prefix: &[u8], after: Option<&[u8]>, limit: usize) -> io::Result<()> {
    // An empty prefix means every key; other prefixes obey the key bounds.
    if !prefix.is_empty() {
        record::validate_key(prefix)?;
    }
    if let Some(after) = after {
        record::validate_key(after)?;
        if !after.starts_with(prefix) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "key scan cursor must start with the prefix",
            ));
        }
    }
    if limit == 0 || limit > MAX_KEY_SCAN_ENTRIES {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "key scan limit must be between 1 and 257",
        ));
    }
    Ok(())
}

// The smallest byte string above every string starting with `prefix`, or
// `None` when no such bound exists (empty or all-0xFF prefix).
fn prefix_end(prefix: &[u8]) -> Option<Vec<u8>> {
    let last = prefix.iter().rposition(|&byte| byte != u8::MAX)?;
    let mut end = prefix[..=last].to_vec();
    end[last] += 1;
    Some(end)
}

impl RecoveredCheckpointView {
    // The caller has run `validate`. Reads index blocks, never log values.
    pub(crate) fn scan_keys(
        &self,
        prefix: &[u8],
        after: Option<&[u8]>,
        limit: usize,
    ) -> io::Result<Vec<Vec<u8>>> {
        let mut keys = Vec::new();
        let mut after = after;
        if after.is_none() && !prefix.is_empty() {
            // Merge bounds are exclusive, so look up the prefix itself first.
            if self.location(prefix)?.is_some() {
                keys.push(prefix.to_vec());
                if keys.len() == limit {
                    return Ok(keys);
                }
            }
            after = Some(prefix);
        }
        // The upper bound keeps tombstones and blocks past the prefix unread.
        let before = prefix_end(prefix);
        self.visit_entries(after, before.as_deref(), |key, _| {
            keys.push(key.to_vec());
            Ok(if keys.len() == limit {
                ControlFlow::Break(())
            } else {
                ControlFlow::Continue(())
            })
        })?;
        Ok(keys)
    }
}
