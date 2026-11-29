//! Seeded open-addressed hash tables for SQL grouping and join hot paths.
//!
//! Each table draws a fresh per-instance seed from [`RandomState`] to preserve
//! collision resistance while avoiding SipHash and heap-allocated bucket lists
//! when looking up integer keys or pre-hashed group keys.
use std::collections::hash_map::RandomState;
use std::hash::{BuildHasher, Hasher};

const EMPTY_INDEX: u32 = u32::MAX;

#[inline(always)]
fn random_seed() -> u64 {
    let mut hasher = RandomState::new().build_hasher();
    hasher.write_u64(0x243f_6a88_85a3_08d3);
    hasher.finish()
}

#[inline(always)]
fn mix_i64(key: i64, seed: u64) -> usize {
    let mut x = (key as u64) ^ seed;
    x = x.wrapping_mul(0x9e37_79b9_7f4a_7c15);
    x ^= x >> 32;
    x as usize
}

/// Open-addressed `i64 -> V` hash map for `Copy` values (`u32`, `CacheSlot`,
/// `(RowIdx, RowIdx)`).
pub(crate) struct IntMap<V: Copy> {
    seed: u64,
    slots: Vec<Option<(i64, V)>>,
    len: usize,
    mask: usize,
}

impl<V: Copy> IntMap<V> {
    pub(crate) fn new() -> Self {
        Self {
            seed: random_seed(),
            slots: Vec::new(),
            len: 0,
            mask: 0,
        }
    }

    #[inline(always)]
    pub(crate) fn len(&self) -> usize {
        self.len
    }

    pub(crate) fn clear(&mut self) {
        self.slots.fill(None);
        self.len = 0;
    }

    #[inline(always)]
    pub(crate) fn get(&self, key: i64) -> Option<V> {
        if self.len == 0 {
            return None;
        }
        let mut idx = mix_i64(key, self.seed) & self.mask;
        loop {
            match self.slots[idx] {
                Some((k, v)) if k == key => return Some(v),
                Some(_) => idx = (idx + 1) & self.mask,
                None => return None,
            }
        }
    }

    #[inline(always)]
    pub(crate) fn get_mut(&mut self, key: i64) -> Option<&mut V> {
        if self.len == 0 {
            return None;
        }
        let mut idx = mix_i64(key, self.seed) & self.mask;
        loop {
            match self.slots[idx] {
                Some((k, _)) if k == key => {
                    return self.slots[idx].as_mut().map(|(_, v)| v);
                }
                Some(_) => idx = (idx + 1) & self.mask,
                None => return None,
            }
        }
    }

    #[inline]
    pub(crate) fn insert(&mut self, key: i64, value: V) -> Option<V> {
        self.maybe_grow();
        let mut idx = mix_i64(key, self.seed) & self.mask;
        loop {
            match &mut self.slots[idx] {
                Some((k, v)) if *k == key => {
                    let prev = *v;
                    *v = value;
                    return Some(prev);
                }
                Some(_) => idx = (idx + 1) & self.mask,
                slot @ None => {
                    *slot = Some((key, value));
                    self.len += 1;
                    return None;
                }
            }
        }
    }

    /// Inserts `value` only if `key` is absent; returns `true` when inserted.
    #[inline]
    pub(crate) fn insert_if_vacant(&mut self, key: i64, value: V) -> bool {
        self.maybe_grow();
        let mut idx = mix_i64(key, self.seed) & self.mask;
        loop {
            match self.slots[idx] {
                Some((k, _)) if k == key => return false,
                Some(_) => idx = (idx + 1) & self.mask,
                None => {
                    self.slots[idx] = Some((key, value));
                    self.len += 1;
                    return true;
                }
            }
        }
    }

    #[inline(always)]
    fn maybe_grow(&mut self) {
        if (self.len + 1) * 10 >= self.slots.len() * 7 {
            self.grow();
        }
    }

    #[cold]
    fn grow(&mut self) {
        let new_cap = if self.slots.is_empty() {
            16
        } else {
            self.slots.len() * 2
        };
        let new_mask = new_cap - 1;
        let mut new_slots = vec![None; new_cap];
        for (key, value) in self.slots.iter().flatten().copied() {
            let mut idx = mix_i64(key, self.seed) & new_mask;
            while new_slots[idx].is_some() {
                idx = (idx + 1) & new_mask;
            }
            new_slots[idx] = Some((key, value));
        }
        self.slots = new_slots;
        self.mask = new_mask;
    }
}

/// Compact `i64 -> u32` table storing `(key, index)` inline with `u32::MAX`
/// sentinel for empty slots (16 bytes per slot, L1-resident for typical
/// `GROUP BY` cardinalities).
pub(crate) struct IntGroupIndex {
    seed: u64,
    slots: Vec<(i64, u32)>,
    len: usize,
    mask: usize,
    null_slot: Option<u32>,
}

impl IntGroupIndex {
    pub(crate) fn new() -> Self {
        Self {
            seed: random_seed(),
            slots: Vec::new(),
            len: 0,
            mask: 0,
            null_slot: None,
        }
    }

    #[inline(always)]
    pub(crate) fn get_null(&self) -> Option<usize> {
        self.null_slot.map(|idx| idx as usize)
    }

    #[inline(always)]
    pub(crate) fn set_null(&mut self, index: usize) {
        self.null_slot = Some(u32::try_from(index).expect("group index fits u32"));
    }

    #[inline(always)]
    pub(crate) fn get(&self, key: i64) -> Option<usize> {
        if self.len == 0 {
            return None;
        }
        let mut idx = mix_i64(key, self.seed) & self.mask;
        loop {
            let (k, v) = self.slots[idx];
            if v == EMPTY_INDEX {
                return None;
            }
            if k == key {
                return Some(v as usize);
            }
            idx = (idx + 1) & self.mask;
        }
    }

    #[inline]
    pub(crate) fn insert(&mut self, key: i64, index: usize) {
        let value = u32::try_from(index).expect("group index fits u32");
        if (self.len + 1) * 10 >= self.slots.len() * 7 {
            self.grow();
        }
        let mut idx = mix_i64(key, self.seed) & self.mask;
        while self.slots[idx].1 != EMPTY_INDEX {
            idx = (idx + 1) & self.mask;
        }
        self.slots[idx] = (key, value);
        self.len += 1;
    }

    #[cold]
    fn grow(&mut self) {
        let new_cap = if self.slots.is_empty() {
            16
        } else {
            self.slots.len() * 2
        };
        let new_mask = new_cap - 1;
        let mut new_slots = vec![(0_i64, EMPTY_INDEX); new_cap];
        for &(key, value) in &self.slots {
            if value == EMPTY_INDEX {
                continue;
            }
            let mut idx = mix_i64(key, self.seed) & new_mask;
            while new_slots[idx].1 != EMPTY_INDEX {
                idx = (idx + 1) & new_mask;
            }
            new_slots[idx] = (key, value);
        }
        self.slots = new_slots;
        self.mask = new_mask;
    }
}

/// Single-hash open-addressed index mapping a pre-computed 64-bit hash to one
/// or more `u32` entry indices without double-hashing or heap bucket `Vec`s.
pub(crate) struct HashGroupIndex {
    slots: Vec<(u64, u32)>,
    len: usize,
    mask: usize,
}

impl HashGroupIndex {
    pub(crate) fn new() -> Self {
        Self {
            slots: Vec::new(),
            len: 0,
            mask: 0,
        }
    }

    #[inline(always)]
    pub(crate) fn find(&self, hash: u64, mut matches: impl FnMut(usize) -> bool) -> Option<usize> {
        if self.len == 0 {
            return None;
        }
        let mut idx = (hash as usize) & self.mask;
        loop {
            let (slot_hash, entry) = self.slots[idx];
            if entry == EMPTY_INDEX {
                return None;
            }
            if slot_hash == hash && matches(entry as usize) {
                return Some(entry as usize);
            }
            idx = (idx + 1) & self.mask;
        }
    }

    #[inline]
    pub(crate) fn insert(&mut self, hash: u64, index: usize) {
        let value = u32::try_from(index).expect("group index fits u32");
        if (self.len + 1) * 10 >= self.slots.len() * 7 {
            self.grow();
        }
        let mut idx = (hash as usize) & self.mask;
        while self.slots[idx].1 != EMPTY_INDEX {
            idx = (idx + 1) & self.mask;
        }
        self.slots[idx] = (hash, value);
        self.len += 1;
    }

    #[cold]
    fn grow(&mut self) {
        let new_cap = if self.slots.is_empty() {
            16
        } else {
            self.slots.len() * 2
        };
        let new_mask = new_cap - 1;
        let mut new_slots = vec![(0_u64, EMPTY_INDEX); new_cap];
        for &(hash, value) in &self.slots {
            if value == EMPTY_INDEX {
                continue;
            }
            let mut idx = (hash as usize) & new_mask;
            while new_slots[idx].1 != EMPTY_INDEX {
                idx = (idx + 1) & new_mask;
            }
            new_slots[idx] = (hash, value);
        }
        self.slots = new_slots;
        self.mask = new_mask;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn int_map_basic_insert_lookup_overwrite_and_clear() {
        let mut map = IntMap::new();
        for i in -200_i64..200 {
            assert_eq!(map.get(i), None);
            assert!(map.insert_if_vacant(i, i * 3));
            assert!(!map.insert_if_vacant(i, 999));
        }
        assert_eq!(map.len(), 400);
        for i in -200_i64..200 {
            assert_eq!(map.get(i), Some(i * 3));
            assert_eq!(map.insert(i, i * 5), Some(i * 3));
            assert_eq!(map.get(i), Some(i * 5));
        }
        map.clear();
        assert_eq!(map.len(), 0);
        assert_eq!(map.get(0), None);
    }

    #[test]
    fn int_group_index_handles_null_and_many_keys() {
        let mut idx = IntGroupIndex::new();
        assert_eq!(idx.get_null(), None);
        idx.set_null(0);
        assert_eq!(idx.get_null(), Some(0));
        for k in 0_i64..512 {
            assert_eq!(idx.get(k), None);
            idx.insert(k, (k + 1) as usize);
        }
        for k in 0_i64..512 {
            assert_eq!(idx.get(k), Some((k + 1) as usize));
        }
    }

    #[test]
    fn hash_group_index_handles_hash_collisions() {
        let mut idx = HashGroupIndex::new();
        for i in 0..32_usize {
            // Deliberately insert colliding hashes to exercise linear probing.
            idx.insert(42, i);
        }
        for target in 0..32_usize {
            assert_eq!(idx.find(42, |e| e == target), Some(target));
        }
        assert_eq!(idx.find(42, |e| e == 99), None);
    }
}
