//! Experimental delta runs for the economy profile.
//!
//! A delta run records the keys changed in one log range `(parent, boundary]`,
//! including tombstones, so a rollover can publish the overlay instead of
//! rewriting the whole base checkpoint. The log stays authoritative: each run
//! carries the SHA-256 of the complete log prefix `[0, boundary]`, and opening
//! replays its range and requires the same changes.
//!
//! Format (`EMDADLT1`), all integers little-endian:
//! header: magic, record codec, log id (16), parent, boundary, prefix digest
//! (32), entry count; entries in strictly increasing key order: key length
//! (u16), key, offset (u64), value length (u32), value checksum (u32), where a
//! tombstone is exactly offset 0, length `u32::MAX`, checksum 0; trailer: the
//! SHA-256 of every preceding byte.
//!
//! This prototype loads a verified run into memory, like the overlay it
//! replaces; a product version would read verified blocks on demand.
#![allow(dead_code)] // Wired into rollover and open in the next prototype step.
use crate::log::ValueLocation;
use crate::record;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::io::{self, Read, Write};
use std::path::Path;
use std::sync::Arc;

const MAGIC: &[u8; 8] = b"EMDADLT1";
const CODEC: u32 = 2;
const HEADER_BYTES: usize = 8 + 4 + 16 + 8 + 8 + 32 + 8;
const ENTRY_FIXED_BYTES: usize = 2 + 8 + 4 + 4;
const TOMBSTONE_LENGTH: u32 = u32::MAX;

pub(crate) type Changes = BTreeMap<Arc<[u8]>, Option<ValueLocation>>;

/// The identity and contents of one verified delta run.
#[derive(Debug, Clone)]
pub(crate) struct DeltaRun {
    pub(crate) log_id: [u8; 16],
    pub(crate) parent: u64,
    pub(crate) boundary: u64,
    pub(crate) prefix_digest: [u8; 32],
    pub(crate) changes: Arc<Changes>,
}

/// Largest encoded run for `max_keys` keys of at most `max_key_bytes` total.
pub(crate) fn max_file_bytes(max_keys: usize, max_key_bytes: usize) -> u64 {
    (HEADER_BYTES + 32) as u64 + max_keys as u64 * ENTRY_FIXED_BYTES as u64 + max_key_bytes as u64
}

pub(crate) fn encode(run: &DeltaRun) -> io::Result<Vec<u8>> {
    if run.boundary <= run.parent || run.changes.is_empty() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "a delta run needs a non-empty range and at least one change",
        ));
    }
    let mut out = Vec::new();
    out.extend_from_slice(MAGIC);
    out.extend_from_slice(&CODEC.to_le_bytes());
    out.extend_from_slice(&run.log_id);
    out.extend_from_slice(&run.parent.to_le_bytes());
    out.extend_from_slice(&run.boundary.to_le_bytes());
    out.extend_from_slice(&run.prefix_digest);
    out.extend_from_slice(&(run.changes.len() as u64).to_le_bytes());
    for (key, location) in run.changes.iter() {
        record::validate_key(key)?;
        out.extend_from_slice(&(key.len() as u16).to_le_bytes());
        out.extend_from_slice(key);
        let (offset, length, checksum) = match location {
            Some(location) => {
                check_location(*location, run.parent, run.boundary)?;
                (location.offset, location.length() as u32, location.checksum)
            }
            None => (0, TOMBSTONE_LENGTH, 0),
        };
        out.extend_from_slice(&offset.to_le_bytes());
        out.extend_from_slice(&length.to_le_bytes());
        out.extend_from_slice(&checksum.to_le_bytes());
    }
    let digest = Sha256::digest(&out);
    out.extend_from_slice(&digest);
    Ok(out)
}

// A value written in the run's range lies inside it.
fn check_location(location: ValueLocation, parent: u64, boundary: u64) -> io::Result<()> {
    let end = location.offset.checked_add(location.length() as u64);
    if location.offset < parent || end.is_none_or(|end| end > boundary) {
        return Err(record::invalid_data(
            "delta run value lies outside its log range",
        ));
    }
    Ok(())
}

/// The SHA-256 of an encoded run, as recorded in the manifest.
pub(crate) fn file_digest(bytes: &[u8]) -> [u8; 32] {
    Sha256::digest(bytes).into()
}

/// Decodes a complete run, requiring the manifest's digest and the canonical
/// encoding of every field.
pub(crate) fn decode(bytes: &[u8], expected_digest: &[u8; 32]) -> io::Result<DeltaRun> {
    let invalid = |message: &'static str| record::invalid_data(message);
    if file_digest(bytes) != *expected_digest {
        return Err(invalid("delta run does not match its recorded digest"));
    }
    if bytes.len() < HEADER_BYTES + 32 || &bytes[..8] != MAGIC {
        return Err(invalid("not a delta run"));
    }
    let (body, trailer) = bytes.split_at(bytes.len() - 32);
    if Sha256::digest(body).as_slice() != trailer {
        return Err(invalid("delta run checksum mismatch"));
    }
    let u32_at = |at: usize| u32::from_le_bytes(body[at..at + 4].try_into().unwrap());
    let u64_at = |at: usize| u64::from_le_bytes(body[at..at + 8].try_into().unwrap());
    if u32_at(8) != CODEC {
        return Err(invalid("unsupported delta run codec"));
    }
    let log_id: [u8; 16] = body[12..28].try_into().unwrap();
    let parent = u64_at(28);
    let boundary = u64_at(36);
    let prefix_digest: [u8; 32] = body[44..76].try_into().unwrap();
    let count = u64_at(76);
    if boundary <= parent || count == 0 {
        return Err(invalid("delta run range or count is invalid"));
    }
    let mut changes = Changes::new();
    let mut at = HEADER_BYTES;
    let mut previous: Option<&[u8]> = None;
    for _ in 0..count {
        if body.len() - at < ENTRY_FIXED_BYTES {
            return Err(invalid("delta run is truncated"));
        }
        let key_len = u16::from_le_bytes(body[at..at + 2].try_into().unwrap()) as usize;
        at += 2;
        if body.len() - at < key_len + ENTRY_FIXED_BYTES - 2 {
            return Err(invalid("delta run is truncated"));
        }
        let key = &body[at..at + key_len];
        record::validate_key(key).map_err(|_| invalid("delta run key is invalid"))?;
        if previous.is_some_and(|previous| previous >= key) {
            return Err(invalid("delta run keys are not strictly ordered"));
        }
        previous = Some(key);
        at += key_len;
        let offset = u64_at(at);
        let length = u32_at(at + 8);
        let checksum = u32_at(at + 12);
        at += 16;
        let location = if length == TOMBSTONE_LENGTH {
            if offset != 0 || checksum != 0 {
                return Err(invalid("delta run tombstone is not canonical"));
            }
            None
        } else {
            if length as usize > record::MAX_VALUE {
                return Err(invalid("delta run value length is invalid"));
            }
            let location = ValueLocation::new(offset, length as usize, checksum);
            check_location(location, parent, boundary)?;
            Some(location)
        };
        changes.insert(Arc::from(key), location);
    }
    if at != body.len() {
        return Err(invalid("delta run has trailing bytes"));
    }
    Ok(DeltaRun {
        log_id,
        parent,
        boundary,
        prefix_digest,
        changes: Arc::new(changes),
    })
}

/// Reads and decodes a run whose manifest records `expected_bytes` and
/// `expected_entries`. The length is checked against both the manifest and
/// `max_bytes` before and after reading, and the entry count before decoding.
pub(crate) fn load(
    path: &Path,
    expected_digest: &[u8; 32],
    expected_bytes: u64,
    expected_entries: u64,
    max_bytes: u64,
) -> io::Result<DeltaRun> {
    if expected_bytes > max_bytes {
        return Err(record::invalid_data("delta run exceeds its size limit"));
    }
    let file = super::selection::open_regular(path)?;
    if file.metadata()?.len() != expected_bytes {
        return Err(record::invalid_data(
            "delta run length does not match its manifest",
        ));
    }
    let capacity = usize::try_from(expected_bytes)
        .map_err(|_| record::invalid_data("delta run exceeds its size limit"))?;
    let mut bytes = Vec::new();
    bytes
        .try_reserve_exact(capacity)
        .map_err(io::Error::other)?;
    file.take(expected_bytes.saturating_add(1))
        .read_to_end(&mut bytes)?;
    if bytes.len() as u64 != expected_bytes {
        return Err(record::invalid_data(
            "delta run length changed while reading",
        ));
    }
    let run = decode(&bytes, expected_digest)?;
    if run.changes.len() as u64 != expected_entries {
        return Err(record::invalid_data(
            "delta run entry count does not match its manifest",
        ));
    }
    Ok(run)
}

/// Writes an encoded run to a new file and synchronizes it, without
/// replacing anything. The caller synchronizes the parent directory.
pub(crate) fn write_new(path: &Path, bytes: &[u8]) -> io::Result<()> {
    let mut file = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)?;
    file.write_all(bytes)?;
    file.sync_all()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run() -> DeltaRun {
        let mut changes = Changes::new();
        changes.insert(Arc::from(&b"a"[..]), Some(ValueLocation::new(120, 5, 77)));
        changes.insert(Arc::from(&b"b"[..]), None);
        changes.insert(
            Arc::from(&[0xffu8; 1024][..]),
            Some(ValueLocation::new(150, 0, 0)),
        );
        DeltaRun {
            log_id: [3; 16],
            parent: 100,
            boundary: 200,
            prefix_digest: [5; 32],
            changes: Arc::new(changes),
        }
    }

    #[test]
    fn roundtrips_and_rejects_every_mutation_and_truncation() {
        let original = run();
        let bytes = encode(&original).unwrap();
        let digest = file_digest(&bytes);
        let decoded = decode(&bytes, &digest).unwrap();
        assert_eq!(decoded.changes, original.changes);
        assert_eq!(
            (
                decoded.log_id,
                decoded.parent,
                decoded.boundary,
                decoded.prefix_digest
            ),
            (
                original.log_id,
                original.parent,
                original.boundary,
                original.prefix_digest
            )
        );
        for length in 0..bytes.len() {
            assert!(decode(&bytes[..length], &file_digest(&bytes[..length])).is_err());
        }
        for index in 0..bytes.len() {
            let mut damaged = bytes.clone();
            damaged[index] ^= 1;
            assert!(decode(&damaged, &digest).is_err(), "{index}");
            // Even with a matching manifest digest, the trailer catches it.
            assert!(decode(&damaged, &file_digest(&damaged)).is_err(), "{index}");
        }
    }

    // Re-sign a body edit so that only the semantic checks can reject it.
    fn resigned(mut bytes: Vec<u8>, edit: impl FnOnce(&mut Vec<u8>)) -> Vec<u8> {
        bytes.truncate(bytes.len() - 32);
        edit(&mut bytes);
        let digest = Sha256::digest(&bytes);
        bytes.extend_from_slice(&digest);
        bytes
    }

    type Edit = Box<dyn Fn(&mut Vec<u8>)>;

    #[test]
    fn rejects_non_canonical_fields_even_when_checksummed() {
        let bytes = encode(&run()).unwrap();
        let first_tail = HEADER_BYTES + 2 + 1;
        let second_tail = first_tail + 16 + 2 + 1;
        let cases: Vec<Edit> = vec![
            // Tombstone with a non-zero offset or checksum.
            Box::new(move |b| b[second_tail] = 1),
            Box::new(move |b| b[second_tail + 12] = 1),
            // Value outside the run's range.
            Box::new(move |b| b[first_tail..first_tail + 8].copy_from_slice(&50u64.to_le_bytes())),
            Box::new(move |b| b[first_tail..first_tail + 8].copy_from_slice(&199u64.to_le_bytes())),
            // Keys out of order.
            Box::new(move |b| b[HEADER_BYTES + 2] = b'c'),
            // Empty range, zero count, wrong codec, extra bytes.
            Box::new(|b| b[36..44].copy_from_slice(&100u64.to_le_bytes())),
            Box::new(|b| b[76..84].copy_from_slice(&0u64.to_le_bytes())),
            Box::new(|b| b[8] = 3),
            Box::new(|b| b.push(0)),
        ];
        for (index, edit) in cases.into_iter().enumerate() {
            let damaged = resigned(bytes.clone(), edit);
            assert!(
                decode(&damaged, &file_digest(&damaged)).is_err(),
                "case {index} was accepted"
            );
        }
    }

    #[test]
    fn refuses_empty_runs_and_out_of_range_values() {
        let mut empty = run();
        empty.changes = Arc::new(Changes::new());
        assert!(encode(&empty).is_err());
        let mut outside = run();
        Arc::make_mut(&mut outside.changes)
            .insert(Arc::from(&b"z"[..]), Some(ValueLocation::new(199, 2, 0)));
        assert!(encode(&outside).is_err());
    }
}
