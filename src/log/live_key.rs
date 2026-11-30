use std::borrow::{Borrow, Cow};
use std::cmp::Ordering;
use std::ops::Deref;

const INLINE_KEY_BYTES: usize = 15;

#[derive(Clone, Debug)]
pub(crate) struct LiveKey(KeyBytes);

#[derive(Clone, Debug)]
enum KeyBytes {
    Inline([u8; INLINE_KEY_BYTES + 1]),
    Heap(Box<[u8]>),
}

impl LiveKey {
    pub(super) fn inline(key: &[u8]) -> Option<Self> {
        let mut bytes = [0; INLINE_KEY_BYTES + 1];
        bytes[..INLINE_KEY_BYTES]
            .get_mut(..key.len())?
            .copy_from_slice(key);
        bytes[INLINE_KEY_BYTES] = key.len() as u8;
        Some(Self(KeyBytes::Inline(bytes)))
    }
}

impl From<&[u8]> for LiveKey {
    fn from(key: &[u8]) -> Self {
        Self::inline(key).unwrap_or_else(|| Self(KeyBytes::Heap(Box::from(key))))
    }
}

impl From<Vec<u8>> for LiveKey {
    fn from(key: Vec<u8>) -> Self {
        Self::inline(&key).unwrap_or_else(|| Self(KeyBytes::Heap(key.into_boxed_slice())))
    }
}

impl From<Cow<'_, [u8]>> for LiveKey {
    fn from(key: Cow<'_, [u8]>) -> Self {
        match key {
            Cow::Borrowed(key) => Self::from(key),
            Cow::Owned(key) => Self::from(key),
        }
    }
}

impl Deref for LiveKey {
    type Target = [u8];

    fn deref(&self) -> &[u8] {
        match &self.0 {
            KeyBytes::Inline(bytes) => &bytes[..bytes[INLINE_KEY_BYTES] as usize],
            KeyBytes::Heap(bytes) => bytes,
        }
    }
}

impl AsRef<[u8]> for LiveKey {
    fn as_ref(&self) -> &[u8] {
        self
    }
}

impl Borrow<[u8]> for LiveKey {
    fn borrow(&self) -> &[u8] {
        self
    }
}

impl PartialEq for LiveKey {
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other) == Ordering::Equal
    }
}

impl Eq for LiveKey {}

impl PartialOrd for LiveKey {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for LiveKey {
    fn cmp(&self, other: &Self) -> Ordering {
        match (&self.0, &other.0) {
            // A zero suffix orders before any nonzero continuation. Equal
            // padded bytes use the last byte to put the shorter key first.
            (KeyBytes::Inline(left), KeyBytes::Inline(right)) => {
                u128::from_be_bytes(*left).cmp(&u128::from_be_bytes(*right))
            }
            _ => self.as_ref().cmp(other.as_ref()),
        }
    }
}

#[cfg(target_pointer_width = "64")]
const _: () = assert!(std::mem::size_of::<LiveKey>() <= std::mem::size_of::<Vec<u8>>());

#[cfg(test)]
mod tests {
    use super::{INLINE_KEY_BYTES, KeyBytes, LiveKey};
    use std::collections::BTreeMap;
    use std::ops::Bound::{Excluded, Included};

    #[test]
    fn padded_words_keep_slice_order_for_zero_suffixes_and_prefixes() {
        let keys: Vec<_> = [0, 1, 127, 255]
            .into_iter()
            .flat_map(|first| {
                (0..=17).flat_map(move |len| {
                    [0, 3, 255].into_iter().map(move |last| {
                        let mut key = vec![0; len];
                        if let Some(byte) = key.first_mut() {
                            *byte = first;
                        }
                        if let Some(byte) = key.last_mut() {
                            *byte = last;
                        }
                        key
                    })
                })
            })
            .collect();
        for left in &keys {
            let packed_left = LiveKey::from(left.as_slice());
            for right in &keys {
                let packed_right = LiveKey::from(right.as_slice());
                assert_eq!(packed_left.cmp(&packed_right), left.cmp(right));
                assert_eq!(packed_left == packed_right, left == right);
            }
        }
    }

    #[test]
    fn ordered_index_keys_compare_and_borrow_as_raw_bytes() {
        let prefix = vec![0; INLINE_KEY_BYTES - 1];
        let mut inline = prefix.clone();
        inline.push(0);
        let mut heap = inline.clone();
        heap.push(0);
        let mut high = prefix.clone();
        high.push(255);
        let mut values = BTreeMap::new();
        for (id, key) in [&heap, &inline, &high, &prefix].into_iter().enumerate() {
            let owned = LiveKey::from(key.clone());
            assert_eq!(owned, LiveKey::from(key.as_slice()));
            assert_eq!(
                matches!(owned.0, KeyBytes::Inline(_)),
                key.len() <= INLINE_KEY_BYTES
            );
            assert!(values.insert(owned, id).is_none());
        }
        assert_eq!(values.get(inline.as_slice()), Some(&1));
        assert_eq!(
            values
                .range::<[u8], _>((Included(prefix.as_slice()), Excluded(high.as_slice())))
                .map(|(_, id)| *id)
                .collect::<Vec<_>>(),
            vec![3, 1, 0],
        );
        assert_eq!(values.remove(heap.as_slice()), Some(0));
    }
}
