//! Experimental disk-block delta runs (`EMDADLT2`).
//!
//! A run is read on demand: opening reads only the fixed header, the block
//! directory and the trailer, and checks them against the trusted manifest
//! digest. Every block read verifies that block's SHA-256 and its agreement
//! with the directory. Opening therefore authenticates the layout, not every
//! entry; a full comparison against the log is a separate, streaming check.
//!
//! Layout (little-endian):
//! - header: magic, codec, level, log id (16), parent, boundary, prefix
//!   digest (32), entries, block count, data bytes;
//! - data: blocks of entries (key length u16, key, offset u64, length u32,
//!   checksum u32; a tombstone is offset 0, length `u32::MAX`, checksum 0),
//!   in strictly increasing key order, each block closed near `TARGET_BLOCK`;
//! - directory: per block, first key length u16, first key, offset u64
//!   (from the data start), length u32, entries u32, SHA-256 (32);
//! - trailer: directory bytes u64, SHA-256 of header and directory (32).
//!
//! The manifest records the trailer digest, the exact file length and the
//! entry count; all must match before any block is used.
use crate::log::ValueLocation;
use crate::record;
use sha2::{Digest, Sha256};
use std::fs::File;
use std::io::{self, BufWriter, Write};
use std::os::unix::fs::FileExt;
use std::path::Path;

const MAGIC: &[u8; 8] = b"EMDADLT2";
const CODEC: u32 = 2;
pub(crate) const HEADER_BYTES: usize = 8 + 4 + 4 + 16 + 8 + 8 + 32 + 8 + 8 + 8;
const TRAILER_BYTES: usize = 8 + 32;
const ENTRY_TAIL: usize = 16;
const TOMBSTONE_LENGTH: u32 = u32::MAX;
/// Blocks close once they reach this size; one entry may extend a block.
pub(crate) const TARGET_BLOCK: usize = 4096;
const MIN_ENTRY: usize = 2 + 1 + ENTRY_TAIL;
const MAX_ENTRY: usize = 2 + record::MAX_KEY + ENTRY_TAIL;
/// Largest block a reader accepts.
pub(crate) const MAX_BLOCK: usize = TARGET_BLOCK + MAX_ENTRY;
const DIRECTORY_FIXED: usize = 2 + 8 + 4 + 4 + 32;

/// One run entry: a key and its change, `None` for a tombstone.
pub(crate) type RunEntry<K = Box<[u8]>> = (K, Option<ValueLocation>);

/// Identity of a run, written in its header.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct RunHeader {
    pub(crate) level: u32,
    pub(crate) log_id: [u8; 16],
    pub(crate) parent: u64,
    pub(crate) boundary: u64,
    pub(crate) prefix_digest: [u8; 32],
}

/// What the manifest records about a written run.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Written {
    pub(crate) digest: [u8; 32],
    pub(crate) file_bytes: u64,
    pub(crate) entries: u64,
}

/// Bounds checked before a run's directory is read or allocated.
#[derive(Clone, Copy, Debug)]
pub(crate) struct OpenLimits {
    pub(crate) max_file_bytes: u64,
    pub(crate) max_directory_bytes: u64,
    pub(crate) max_blocks: u64,
}

#[derive(Debug)]
struct BlockInfo {
    first_key: Box<[u8]>,
    offset: u64,
    length: u32,
    entries: u32,
    digest: [u8; 32],
}

fn invalid(message: &'static str) -> io::Error {
    record::invalid_data(message)
}

fn encode_entry(out: &mut Vec<u8>, key: &[u8], location: Option<ValueLocation>) {
    out.extend_from_slice(&(key.len() as u16).to_le_bytes());
    out.extend_from_slice(key);
    let (offset, length, checksum) = match location {
        Some(location) => (location.offset, location.length() as u32, location.checksum),
        None => (0, TOMBSTONE_LENGTH, 0),
    };
    out.extend_from_slice(&offset.to_le_bytes());
    out.extend_from_slice(&length.to_le_bytes());
    out.extend_from_slice(&checksum.to_le_bytes());
}

fn check_location(location: ValueLocation, parent: u64, boundary: u64) -> io::Result<()> {
    let end = location.offset.checked_add(location.length() as u64);
    if location.offset < parent || end.is_none_or(|end| end > boundary) {
        return Err(invalid("delta run value lies outside its log range"));
    }
    Ok(())
}

fn encode_header(header: &RunHeader, entries: u64, blocks: u64, data: u64) -> Vec<u8> {
    let mut out = Vec::with_capacity(HEADER_BYTES);
    out.extend_from_slice(MAGIC);
    out.extend_from_slice(&CODEC.to_le_bytes());
    out.extend_from_slice(&header.level.to_le_bytes());
    out.extend_from_slice(&header.log_id);
    out.extend_from_slice(&header.parent.to_le_bytes());
    out.extend_from_slice(&header.boundary.to_le_bytes());
    out.extend_from_slice(&header.prefix_digest);
    out.extend_from_slice(&entries.to_le_bytes());
    out.extend_from_slice(&blocks.to_le_bytes());
    out.extend_from_slice(&data.to_le_bytes());
    out
}

/// Writes a run to a new file from entries in strictly increasing key order.
/// The data region streams to disk; only the directory is held in memory,
/// within `max_directory_bytes`. The file is synchronized before returning.
/// On any error the partly written file, which this call created, is removed.
pub(crate) fn write_new<K: AsRef<[u8]>>(
    path: &Path,
    header: RunHeader,
    max_directory_bytes: u64,
    entries: impl IntoIterator<Item = io::Result<RunEntry<K>>>,
) -> io::Result<Written> {
    let mut created = false;
    let result = write_created(path, header, max_directory_bytes, entries, &mut created);
    if result.is_err() && created {
        let _ = std::fs::remove_file(path);
    }
    result
}

fn write_created<K: AsRef<[u8]>>(
    path: &Path,
    header: RunHeader,
    max_directory_bytes: u64,
    entries: impl IntoIterator<Item = io::Result<RunEntry<K>>>,
    created: &mut bool,
) -> io::Result<Written> {
    if header.boundary <= header.parent {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "a delta run needs a non-empty log range",
        ));
    }
    let file = std::fs::OpenOptions::new()
        .read(true)
        .write(true)
        .create_new(true)
        .open(path)?;
    *created = true;
    let mut out = BufWriter::new(&file);
    // Reserve the header; it is written once the counts are known.
    out.write_all(&[0; HEADER_BYTES])?;
    let mut directory = Vec::new();
    let mut block = Vec::with_capacity(MAX_BLOCK);
    let mut block_first: Option<Box<[u8]>> = None;
    let mut block_entries = 0_u32;
    let mut data = 0_u64;
    let mut count = 0_u64;
    let mut blocks = 0_u64;
    let mut previous: Option<K> = None;
    let flush = |block: &mut Vec<u8>,
                 first: &mut Option<Box<[u8]>>,
                 block_entries: &mut u32,
                 data: &mut u64,
                 directory: &mut Vec<u8>,
                 blocks: &mut u64,
                 out: &mut BufWriter<&File>|
     -> io::Result<()> {
        let Some(first) = first.take() else {
            return Ok(());
        };
        let digest = Sha256::digest(&block[..]);
        directory.extend_from_slice(&(first.len() as u16).to_le_bytes());
        directory.extend_from_slice(&first);
        directory.extend_from_slice(&data.to_le_bytes());
        directory.extend_from_slice(&(block.len() as u32).to_le_bytes());
        directory.extend_from_slice(&block_entries.to_le_bytes());
        directory.extend_from_slice(&digest);
        if directory.len() as u64 > max_directory_bytes {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "delta run directory exceeds its limit",
            ));
        }
        out.write_all(block)?;
        *data += block.len() as u64;
        *blocks += 1;
        *block_entries = 0;
        block.clear();
        Ok(())
    };
    for entry in entries {
        let (key, location) = entry?;
        record::validate_key(key.as_ref())?;
        if previous
            .as_ref()
            .is_some_and(|previous| previous.as_ref() >= key.as_ref())
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "delta run entries are not strictly ordered",
            ));
        }
        if let Some(location) = location {
            check_location(location, header.parent, header.boundary)?;
        }
        if block_first.is_none() {
            block_first = Some(Box::from(key.as_ref()));
        }
        encode_entry(&mut block, key.as_ref(), location);
        block_entries += 1;
        count += 1;
        if block.len() >= TARGET_BLOCK {
            flush(
                &mut block,
                &mut block_first,
                &mut block_entries,
                &mut data,
                &mut directory,
                &mut blocks,
                &mut out,
            )?;
        }
        previous = Some(key);
    }
    flush(
        &mut block,
        &mut block_first,
        &mut block_entries,
        &mut data,
        &mut directory,
        &mut blocks,
        &mut out,
    )?;
    if count == 0 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "a delta run needs at least one change",
        ));
    }
    out.write_all(&directory)?;
    let head = encode_header(&header, count, blocks, data);
    let mut meta = Sha256::new();
    meta.update(&head);
    meta.update(&directory);
    let digest: [u8; 32] = meta.finalize().into();
    out.write_all(&(directory.len() as u64).to_le_bytes())?;
    out.write_all(&digest)?;
    out.flush()?;
    drop(out);
    file.write_all_at(&head, 0)?;
    file.sync_all()?;
    Ok(Written {
        digest,
        file_bytes: (HEADER_BYTES as u64) + data + directory.len() as u64 + TRAILER_BYTES as u64,
        entries: count,
    })
}

/// An opened run: its verified header and directory, and the file.
pub(crate) struct BlockRun {
    pub(crate) header: RunHeader,
    pub(crate) entries: u64,
    file: File,
    blocks: Vec<BlockInfo>,
    // Built from the run's first complete, verified stream (every path that
    // makes a run usable reads it whole: open verification, publication
    // readback, merges). Until then lookups read the block.
    filter: std::sync::OnceLock<KeyFilter>,
}

/// An in-memory Bloom filter over a run's keys (about 10 bits per key, 7
/// probes, near 1% false positives). It never reports a present key absent,
/// so a negative answer skips the block read; a false positive costs one.
pub(crate) struct KeyFilter {
    bits: Vec<u64>,
}

const FILTER_BITS_PER_KEY: u64 = 10;
const FILTER_PROBES: u64 = 7;

impl KeyFilter {
    fn new(entries: u64) -> Self {
        let words = (entries.max(1) * FILTER_BITS_PER_KEY).div_ceil(64) as usize;
        Self {
            bits: vec![0; words],
        }
    }

    fn probes(&self, key: &[u8]) -> impl Iterator<Item = (usize, u64)> {
        // FNV-1a, then a splitmix64 step for the second hash.
        let mut first = 0xcbf2_9ce4_8422_2325_u64;
        for byte in key {
            first ^= u64::from(*byte);
            first = first.wrapping_mul(0x0100_0000_01b3);
        }
        let mut second = first.wrapping_add(0x9e37_79b9_7f4a_7c15);
        second = (second ^ (second >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
        second = (second ^ (second >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
        second ^= second >> 31;
        let bits = self.bits.len() as u64 * 64;
        (0..FILTER_PROBES).map(move |probe| {
            let bit = first.wrapping_add(probe.wrapping_mul(second | 1)) % bits;
            ((bit / 64) as usize, 1_u64 << (bit % 64))
        })
    }

    fn insert(&mut self, key: &[u8]) {
        let probes: Vec<_> = self.probes(key).collect();
        for (word, mask) in probes {
            self.bits[word] |= mask;
        }
    }

    fn may_contain(&self, key: &[u8]) -> bool {
        self.probes(key)
            .all(|(word, mask)| self.bits[word] & mask != 0)
    }

    #[cfg(test)]
    fn bytes(&self) -> usize {
        self.bits.len() * 8
    }
}

impl std::fmt::Debug for BlockRun {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("BlockRun")
            .field("header", &self.header)
            .field("entries", &self.entries)
            .field("blocks", &self.blocks.len())
            .finish()
    }
}

fn u32_at(bytes: &[u8], at: usize) -> u32 {
    u32::from_le_bytes(bytes[at..at + 4].try_into().expect("four bytes"))
}
fn u64_at(bytes: &[u8], at: usize) -> u64 {
    u64::from_le_bytes(bytes[at..at + 8].try_into().expect("eight bytes"))
}

impl BlockRun {
    /// Opens a run, checking the exact length, the header and directory
    /// against the manifest digest, and the directory's complete, ordered
    /// coverage of the data region. No data block is read.
    pub(crate) fn open(path: &Path, expected: Written, limits: OpenLimits) -> io::Result<Self> {
        if expected.file_bytes > limits.max_file_bytes {
            return Err(invalid("delta run exceeds its size limit"));
        }
        let file = super::selection::open_regular(path)?;
        let length = file.metadata()?.len();
        if length != expected.file_bytes || length < (HEADER_BYTES + TRAILER_BYTES) as u64 {
            return Err(invalid("delta run length does not match its manifest"));
        }
        let mut head = [0_u8; HEADER_BYTES];
        file.read_exact_at(&mut head, 0)?;
        let mut trailer = [0_u8; TRAILER_BYTES];
        file.read_exact_at(&mut trailer, length - TRAILER_BYTES as u64)?;
        if &head[..8] != MAGIC || u32_at(&head, 8) != CODEC {
            return Err(invalid("not a supported delta run"));
        }
        let header = RunHeader {
            level: u32_at(&head, 12),
            log_id: head[16..32].try_into().expect("log id"),
            parent: u64_at(&head, 32),
            boundary: u64_at(&head, 40),
            prefix_digest: head[48..80].try_into().expect("digest"),
        };
        let entries = u64_at(&head, 80);
        let block_count = u64_at(&head, 88);
        let data = u64_at(&head, 96);
        let directory_bytes = u64_at(&trailer, 0);
        if header.boundary <= header.parent
            || entries == 0
            || entries != expected.entries
            || entries > data / MIN_ENTRY as u64
            || block_count == 0
            || block_count > limits.max_blocks
            || block_count > entries
            || block_count > directory_bytes / (DIRECTORY_FIXED + 1) as u64
            || directory_bytes > limits.max_directory_bytes
        {
            return Err(invalid("delta run header is invalid or exceeds its limits"));
        }
        let total = (HEADER_BYTES as u64)
            .checked_add(data)
            .and_then(|sum| sum.checked_add(directory_bytes))
            .and_then(|sum| sum.checked_add(TRAILER_BYTES as u64));
        if total != Some(length) {
            return Err(invalid("delta run regions do not cover the file exactly"));
        }
        let mut directory = Vec::new();
        directory
            .try_reserve_exact(directory_bytes as usize)
            .map_err(io::Error::other)?;
        directory.resize(directory_bytes as usize, 0);
        file.read_exact_at(&mut directory, HEADER_BYTES as u64 + data)?;
        let mut meta = Sha256::new();
        meta.update(head);
        meta.update(&directory);
        let digest: [u8; 32] = meta.finalize().into();
        if digest != expected.digest || trailer[8..] != digest {
            return Err(invalid("delta run does not match its recorded digest"));
        }
        let mut blocks = Vec::new();
        blocks
            .try_reserve_exact(block_count as usize)
            .map_err(io::Error::other)?;
        let mut at = 0;
        let mut covered = 0_u64;
        let mut counted = 0_u64;
        for _ in 0..block_count {
            if directory.len() - at < DIRECTORY_FIXED {
                return Err(invalid("delta run directory is truncated"));
            }
            let key_len = u16::from_le_bytes([directory[at], directory[at + 1]]) as usize;
            at += 2;
            if directory.len() - at < key_len + DIRECTORY_FIXED - 2 {
                return Err(invalid("delta run directory is truncated"));
            }
            let first_key: Box<[u8]> = directory[at..at + key_len].into();
            record::validate_key(&first_key).map_err(|_| invalid("delta run key is invalid"))?;
            at += key_len;
            let offset = u64_at(&directory, at);
            let block_len = u32_at(&directory, at + 8);
            let block_entries = u32_at(&directory, at + 12);
            let block_digest: [u8; 32] = directory[at + 16..at + 48].try_into().expect("digest");
            at += 48;
            if offset != covered
                || block_len == 0
                || block_len as usize > MAX_BLOCK
                || block_entries == 0
                || block_entries as usize > block_len as usize / MIN_ENTRY
                || blocks
                    .last()
                    .is_some_and(|last: &BlockInfo| last.first_key >= first_key)
            {
                return Err(invalid("delta run blocks are not contiguous and ordered"));
            }
            covered += u64::from(block_len);
            counted += u64::from(block_entries);
            blocks.push(BlockInfo {
                first_key,
                offset,
                length: block_len,
                entries: block_entries,
                digest: block_digest,
            });
        }
        if at != directory.len() || covered != data || counted != entries {
            return Err(invalid("delta run directory does not cover its data"));
        }
        Ok(Self {
            header,
            entries,
            file,
            blocks,
            filter: std::sync::OnceLock::new(),
        })
    }

    pub(crate) fn block_count(&self) -> usize {
        self.blocks.len()
    }

    /// Reads and fully verifies one block, returning its entries.
    pub(crate) fn read_block(&self, index: usize) -> io::Result<Vec<RunEntry>> {
        // The directory check bounds the count by the block's encoded length.
        let mut entries = Vec::with_capacity(self.blocks[index].entries as usize);
        self.visit_block(index, |key, location| entries.push((key.into(), location)))?;
        Ok(entries)
    }

    /// Keep callback results private until the entire block passes validation.
    /// Point lookups borrow keys directly from the block without building a stream.
    fn visit_block(
        &self,
        index: usize,
        mut visit: impl FnMut(&[u8], Option<ValueLocation>),
    ) -> io::Result<()> {
        let info = &self.blocks[index];
        let mut bytes = vec![0_u8; info.length as usize];
        self.file
            .read_exact_at(&mut bytes, HEADER_BYTES as u64 + info.offset)?;
        if Sha256::digest(&bytes).as_slice() != info.digest {
            return Err(invalid("delta run block checksum mismatch"));
        }
        let next_first = self
            .blocks
            .get(index + 1)
            .map(|next| next.first_key.as_ref());
        let mut previous: Option<&[u8]> = None;
        let mut count = 0;
        let mut at = 0;
        while at < bytes.len() {
            if bytes.len() - at < 2 + ENTRY_TAIL {
                return Err(invalid("delta run block is truncated"));
            }
            let key_len = u16::from_le_bytes([bytes[at], bytes[at + 1]]) as usize;
            at += 2;
            if bytes.len() - at < key_len + ENTRY_TAIL {
                return Err(invalid("delta run block is truncated"));
            }
            let key = &bytes[at..at + key_len];
            record::validate_key(key).map_err(|_| invalid("delta run key is invalid"))?;
            at += key_len;
            let offset = u64_at(&bytes, at);
            let length = u32_at(&bytes, at + 8);
            let checksum = u32_at(&bytes, at + 12);
            at += ENTRY_TAIL;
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
                check_location(location, self.header.parent, self.header.boundary)?;
                Some(location)
            };
            let ordered = match previous {
                None => key == info.first_key.as_ref(),
                Some(previous) => previous < key,
            };
            if !ordered || next_first.is_some_and(|next| key >= next) {
                return Err(invalid("delta run block disagrees with its directory"));
            }
            previous = Some(key);
            count += 1;
            visit(key, location);
        }
        if count != info.entries {
            return Err(invalid("delta run block entry count mismatch"));
        }
        Ok(())
    }

    /// The block to start a scan above `after`: the one that could hold it.
    pub(crate) fn seek_block(&self, after: Option<&[u8]>) -> usize {
        after.and_then(|key| self.block_for(key)).unwrap_or(0)
    }

    fn block_for(&self, key: &[u8]) -> Option<usize> {
        // The last block whose first key is <= key.
        let position = self
            .blocks
            .partition_point(|block| &block.first_key[..] <= key);
        position.checked_sub(1)
    }

    /// The change recorded for `key`: `None` when absent, `Some(None)` for a
    /// tombstone. Only the one block that can hold it is read and verified.
    pub(crate) fn get(&self, key: &[u8]) -> io::Result<Option<Option<ValueLocation>>> {
        if self
            .filter
            .get()
            .is_some_and(|filter| !filter.may_contain(key))
        {
            return Ok(None);
        }
        let Some(index) = self.block_for(key) else {
            return Ok(None);
        };
        let mut found = None;
        self.visit_block(index, |candidate, location| {
            if candidate == key {
                found = Some(location);
            }
        })?;
        Ok(found)
    }

    fn pending_filter(&self) -> Option<KeyFilter> {
        self.filter
            .get()
            .is_none()
            .then(|| KeyFilter::new(self.entries))
    }

    /// Compare in order while keys still borrow the verified block buffer.
    /// A partial traversal or a failed block must never publish a filter.
    pub(super) fn matches_entries<'a>(
        &self,
        mut expected: impl Iterator<Item = (&'a [u8], Option<ValueLocation>)>,
    ) -> io::Result<bool> {
        let mut filter = self.pending_filter();
        let mut seen = 0;
        for index in 0..self.blocks.len() {
            let mut matches = true;
            self.visit_block(index, |key, location| {
                matches = matches && expected.next() == Some((key, location));
                if matches {
                    seen += 1;
                    if let Some(filter) = &mut filter {
                        filter.insert(key);
                    }
                }
            })?;
            if !matches {
                return Ok(false);
            }
        }
        if seen != self.entries || expected.next().is_some() {
            return Ok(false);
        }
        if let Some(filter) = filter {
            let _ = self.filter.set(filter);
        }
        Ok(true)
    }

    /// Streams every entry in key order, verifying each block as it is read.
    pub(crate) fn stream(&self) -> RunStream<'_> {
        RunStream {
            run: self,
            block: 0,
            entries: Vec::new().into_iter(),
            filter: self.pending_filter(),
            seen: 0,
            failed: false,
        }
    }

    /// Bytes of the run's key filter, once built.
    #[cfg(test)]
    pub(crate) fn filter_bytes(&self) -> usize {
        self.filter.get().map_or(0, KeyFilter::bytes)
    }
}

/// A verified, ordered stream over one run's entries, one block at a time.
pub(crate) struct RunStream<'a> {
    run: &'a BlockRun,
    block: usize,
    entries: std::vec::IntoIter<RunEntry>,
    // Filled while streaming; installed only after a complete stream of
    // every verified block without error.
    filter: Option<KeyFilter>,
    seen: u64,
    failed: bool,
}

impl Iterator for RunStream<'_> {
    type Item = io::Result<RunEntry>;

    fn next(&mut self) -> Option<Self::Item> {
        loop {
            if let Some(entry) = self.entries.next() {
                if let Some(filter) = &mut self.filter {
                    filter.insert(&entry.0);
                }
                self.seen += 1;
                return Some(Ok(entry));
            }
            if self.block >= self.run.blocks.len() {
                if !self.failed && self.seen == self.run.entries {
                    if let Some(filter) = self.filter.take() {
                        let _ = self.run.filter.set(filter);
                    }
                }
                return None;
            }
            match self.run.read_block(self.block) {
                Ok(entries) => {
                    self.block += 1;
                    self.entries = entries.into_iter();
                }
                Err(error) => {
                    self.block = self.run.blocks.len();
                    self.failed = true;
                    return Some(Err(error));
                }
            }
        }
    }
}

/// Merges runs covering contiguous, increasing log ranges (oldest first)
/// into one ordered stream; for a key in several runs the newest wins and
/// tombstones are kept. Memory is one block per input.
pub(crate) struct MergeStream<'a> {
    // Oldest first.
    inputs: Vec<std::iter::Peekable<RunStream<'a>>>,
    failed: bool,
}

/// Checks that `runs` (oldest first) cover contiguous ranges of one log.
pub(crate) fn check_contiguous(runs: &[&BlockRun]) -> io::Result<()> {
    if runs.is_empty() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "nothing to merge",
        ));
    }
    for pair in runs.windows(2) {
        if pair[1].header.parent != pair[0].header.boundary
            || pair[1].header.log_id != pair[0].header.log_id
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "merged runs must cover contiguous ranges of one log",
            ));
        }
    }
    Ok(())
}

pub(crate) fn merge<'a>(runs: &[&'a BlockRun]) -> io::Result<MergeStream<'a>> {
    check_contiguous(runs)?;
    Ok(MergeStream {
        inputs: runs.iter().map(|run| run.stream().peekable()).collect(),
        failed: false,
    })
}

impl Iterator for MergeStream<'_> {
    type Item = io::Result<RunEntry>;

    fn next(&mut self) -> Option<Self::Item> {
        if self.failed {
            return None;
        }
        // Surface any read error first.
        for input in &mut self.inputs {
            if let Some(Err(_)) = input.peek() {
                self.failed = true;
                return input.next();
            }
        }
        let smallest = self
            .inputs
            .iter_mut()
            .filter_map(|input| match input.peek() {
                Some(Ok((key, _))) => Some(key.clone()),
                _ => None,
            })
            .min()?;
        let mut chosen = None;
        // Inputs are oldest first, so the last match is the newest.
        for input in &mut self.inputs {
            if matches!(input.peek(), Some(Ok((key, _))) if *key == smallest) {
                chosen = input.next();
            }
        }
        chosen
    }
}

#[cfg(test)]
mod tests;
