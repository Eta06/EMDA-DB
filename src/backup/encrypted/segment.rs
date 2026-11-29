use super::{
    BackupInfo, EncryptedLog, FullLogBackupLimits, Layout, available_parent_directory,
    check_scan_limit, seal_archive,
};
use crate::log::Log;
use crate::log_io::LogIo;
use crate::publication_outcome::{self, PublicationFailure};
use crate::{Store, directory, record};
use sha2::{Digest, Sha256};
use std::{io, path::Path};
use zeroize::Zeroizing;

const MAGIC: &[u8; 8] = b"EMDADEL1";
const META: u64 = 48;

#[derive(Clone, Copy)]
enum SegmentExtent {
    EntireSuffix,
    BoundedPage,
}

impl Store {
    /// Exports the witnessed records after an earlier archive's logical end.
    /// The segment pins the preceding log's digest. Success acknowledges the
    /// artifact's local publication; foreground writes keep their usual semantics.
    pub fn export_encrypted_log_segment(
        &self,
        start: u64,
        destination: impl AsRef<Path>,
        archive_key: &[u8; 32],
        limits: FullLogBackupLimits,
    ) -> Result<(), PublicationFailure> {
        self.try_export_encrypted_log_segment(start, destination, archive_key, limits)?
            .ok_or_else(|| {
                PublicationFailure::NotPublished(record::invalid_data(
                    "segment requires an earlier witnessed boundary",
                ))
            })
    }

    /// Like segment export, with an idle result when the requested cursor
    /// matches the witnessed end captured by this call.
    pub fn try_export_encrypted_log_segment(
        &self,
        start: u64,
        destination: impl AsRef<Path>,
        key: &[u8; 32],
        limits: FullLogBackupLimits,
    ) -> Result<Option<()>, PublicationFailure> {
        self.export_segment_after_capture(
            start,
            destination.as_ref(),
            key,
            limits,
            SegmentExtent::EntireSuffix,
            || {},
        )
    }

    /// Emits a complete-record prefix of the pending suffix within the
    /// configured capacities. An up-to-date cursor returns `None`.
    pub fn try_export_encrypted_log_page(
        &self,
        start: u64,
        destination: impl AsRef<Path>,
        key: &[u8; 32],
        limits: FullLogBackupLimits,
    ) -> Result<Option<()>, PublicationFailure> {
        self.export_segment_after_capture(
            start,
            destination.as_ref(),
            key,
            limits,
            SegmentExtent::BoundedPage,
            || {},
        )
    }

    fn export_segment_after_capture(
        &self,
        start: u64,
        destination: &Path,
        archive_key: &[u8; 32],
        limits: FullLogBackupLimits,
        extent: SegmentExtent,
        captured: impl FnOnce(),
    ) -> Result<Option<()>, PublicationFailure> {
        publication_outcome::track(|tracker| {
            let parent = available_parent_directory(destination)?;
            let (log, end) = self.capture_replication_log()?;
            captured();
            if log.is_legacy() || start < crate::witness::LOG_HEADER_SIZE as u64 || start > end {
                return Err(record::invalid_data(
                    "segment requires an earlier witnessed boundary",
                ));
            }
            if start == end {
                return Ok(None);
            }
            let end = match extent {
                SegmentExtent::EntireSuffix => end,
                SegmentExtent::BoundedPage => bounded_end(log, start, end, limits)?,
            };
            let bytes = end - start;
            let layout = Layout::create(
                bytes
                    .checked_add(META)
                    .ok_or_else(|| record::invalid_data("segment length overflow"))?,
            )?;
            admit(
                &layout,
                limits,
                bytes
                    .checked_mul(3)
                    .and_then(|value| value.checked_add(start))
                    .and_then(|value| value.checked_add(META)),
            )?;
            let mut prefix = Sha256::new();
            log.visit_records_with_digest(0, start, start, &mut prefix, |_, _| Ok(()))?;
            log.visit_synchronized_range(start, end, |_, _| Ok(()))?;
            let mut header = [0; META as usize];
            header[..8].copy_from_slice(MAGIC);
            header[8..16].copy_from_slice(&start.to_le_bytes());
            header[16..].copy_from_slice(&prefix.finalize());
            let (mut stage, reader, info) =
                seal_archive(layout, parent, archive_key, |out, offset| {
                    if offset >= META {
                        return log.read_bytes(out, start + offset - META);
                    }
                    let count = out.len().min((META - offset) as usize);
                    out[..count].copy_from_slice(&header[offset as usize..offset as usize + count]);
                    if count < out.len() {
                        log.read_bytes(&mut out[count..], start)?;
                    }
                    Ok(())
                })?;
            verify_blob(&reader, &info)?;
            tracker.begin_publication();
            stage.publish(destination)?;
            directory::sync_existing(parent)?;
            stage.publication_synchronized();
            Ok(Some(()))
        })
    }
}

fn bounded_end(log: &Log, start: u64, end: u64, limits: FullLogBackupLimits) -> io::Result<u64> {
    let framing = (super::HEADER + super::TAG + super::FOOTER) as u64;
    let tag = super::TAG as u64;
    let frame = super::CHUNK + tag;
    let available = limits
        .max_file_bytes
        .unwrap_or(u64::MAX)
        .saturating_sub(framing);
    let payload = (available / frame) * super::CHUNK + (available % frame).saturating_sub(tag);
    let file_bytes = payload.min(super::MAX_LOG_LEN).saturating_sub(META);
    let scan_available = limits
        .max_log_scan_bytes
        .unwrap_or(u64::MAX)
        .saturating_sub(start)
        .saturating_sub(META);
    if end - start <= file_bytes.min(scan_available / 3) {
        return Ok(end);
    }

    // Charge an additional pass for boundary discovery. Each fitting header
    // is smaller than its corresponding record. Leave room for a lookahead
    // header when the next record would cross the capacity.
    let header_len = record::HEADER_SIZE as u64;
    let capacity = file_bytes.min(scan_available.saturating_sub(header_len) / 4);
    let mut next = start;
    while next < end && capacity - (next - start) >= header_len {
        if end - next < header_len {
            return Err(record::invalid_data(
                "incomplete synchronized record header",
            ));
        }
        let mut header = [0; record::HEADER_SIZE];
        log.read_bytes(&mut header, next)?;
        let record_len = record::Header::parse(&header)?.record_len();
        if record_len > end - next {
            return Err(record::invalid_data("incomplete synchronized record"));
        }
        if record_len > capacity - (next - start) {
            break;
        }
        next += record_len;
    }
    if next == start {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "replication page cannot fit the next log record",
        ));
    }
    Ok(next)
}

/// Applies a segment to the exact authenticated base archive and publishes
/// a new full encrypted archive. A subsequent segment can use that archive
/// as its base. Source, segment and any existing destination stay intact.
pub fn apply_encrypted_log_segment(
    base: impl AsRef<Path>,
    segment: impl AsRef<Path>,
    destination: impl AsRef<Path>,
    key: &[u8; 32],
    limits: FullLogBackupLimits,
) -> Result<(), PublicationFailure> {
    apply_encrypted_log_segment_with_report(base, segment, destination, key, limits).map(|_| ())
}

/// Applies a segment and returns the verified logical length of the archive
/// after its publication has synchronized.
pub fn apply_encrypted_log_segment_with_report(
    base: impl AsRef<Path>,
    segment: impl AsRef<Path>,
    destination: impl AsRef<Path>,
    key: &[u8; 32],
    limits: FullLogBackupLimits,
) -> Result<u64, PublicationFailure> {
    publication_outcome::track(|tracker| {
        let destination = destination.as_ref();
        let parent = available_parent_directory(destination)?;
        let (base, old) = open(base.as_ref(), key)?;
        let (delta, tail) = open(segment.as_ref(), key)?;
        let mut header = [0; META as usize];
        delta.read_exact_at(&mut header, 0)?;
        let start = u64::from_le_bytes(header[8..16].try_into().expect("fixed header"));
        if &header[..8] != MAGIC
            || start != old.log_len
            || header[16..] != old.digest
            || tail.log_len <= META
        {
            return Err(record::invalid_data(
                "segment does not follow the supplied archive",
            ));
        }
        let combined = start + tail.log_len - META;
        let layout = Layout::create(combined)?;
        admit(
            &layout,
            limits,
            combined
                .checked_mul(2)
                .and_then(|value| value.checked_add(start + tail.log_len)),
        )?;
        // Check the digest of exactly the input bytes copied into the stage.
        let mut base_digest = Sha256::new();
        let mut tail_digest = Sha256::new();
        tail_digest.update(header);
        let (mut stage, reader, result) = seal_archive(layout, parent, key, |out, offset| {
            let old_count = (out.len() as u64).min(start.saturating_sub(offset)) as usize;
            let (old_bytes, new_bytes) = out.split_at_mut(old_count);
            if !old_bytes.is_empty() {
                base.read_exact_at(old_bytes, offset)?;
                base_digest.update(old_bytes);
            }
            if !new_bytes.is_empty() {
                delta.read_exact_at(new_bytes, META + offset + old_count as u64 - start)?;
                tail_digest.update(new_bytes);
            }
            Ok(())
        })?;
        if <[u8; 32]>::from(base_digest.finalize()) != old.digest
            || <[u8; 32]>::from(tail_digest.finalize()) != tail.digest
        {
            return Err(record::invalid_data("encrypted archive digest mismatch"));
        }
        Log::verify_io_digest(Box::new(reader), result.log_len, &result.digest)?;
        tracker.begin_publication();
        stage.publish(destination)?;
        directory::sync_existing(parent)?;
        stage.publication_synchronized();
        Ok(result.log_len)
    })
}

fn open(path: &Path, key: &[u8; 32]) -> io::Result<(EncryptedLog, BackupInfo)> {
    EncryptedLog::open(
        directory::open_regular_readonly(path, "archive is not a regular file")?,
        key,
    )
}

fn admit(layout: &Layout, limits: FullLogBackupLimits, scans: Option<u64>) -> io::Result<()> {
    if limits
        .max_file_bytes
        .is_some_and(|limit| layout.file_len() > limit)
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "archive exceeds configured file limit",
        ));
    }
    check_scan_limit(
        scans,
        limits.max_log_scan_bytes,
        "archive exceeds configured scan limit",
    )
}

fn verify_blob(reader: &EncryptedLog, info: &BackupInfo) -> io::Result<()> {
    let mut buffer = Zeroizing::new(vec![0; super::CHUNK as usize]);
    let mut digest = Sha256::new();
    let mut offset = 0;
    while offset < info.log_len {
        let count = (info.log_len - offset).min(buffer.len() as u64) as usize;
        reader.read_exact_at(&mut buffer[..count], offset)?;
        digest.update(&buffer[..count]);
        offset += count as u64;
    }
    if <[u8; 32]>::from(digest.finalize()) != info.digest {
        return Err(record::invalid_data("encrypted archive digest mismatch"));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn apply_checks_each_input_digest_before_publishing() {
        use std::io::Write;

        fn write_fixture(path: &Path, bytes: &[u8], secret: &[u8; 32], mut digest: [u8; 32]) {
            let layout = Layout::create(bytes.len() as u64).unwrap();
            let key = layout.key(secret).unwrap();
            let mut file = std::fs::File::create(path).unwrap();
            file.write_all(&layout.header).unwrap();
            layout.write_frame(&mut file, &key, 0, &mut []).unwrap();
            for (index, chunk) in bytes.chunks(super::super::CHUNK as usize).enumerate() {
                layout
                    .write_frame(&mut file, &key, index as u64 + 1, &mut chunk.to_vec())
                    .unwrap();
            }
            layout
                .write_frame(&mut file, &key, u64::MAX, &mut digest)
                .unwrap();
        }

        let root = tempfile::tempdir().unwrap();
        let key = [71; 32];
        let store_path = root.path().join("source");
        let store = Store::open(&store_path).unwrap();
        let log = store_path.join("records.log");
        store.put(b"one", b"base").unwrap();
        let first = std::fs::read(&log).unwrap();
        store.put(b"two", b"suffix").unwrap();
        let both = std::fs::read(&log).unwrap();
        let base = root.path().join("base");
        let delta = root.path().join("delta");
        let output = root.path().join("output");

        for (bad_base, bad_tail) in [(true, false), (false, true), (false, false)] {
            let base_digest = if bad_base {
                [0; 32]
            } else {
                Sha256::digest(&first).into()
            };
            write_fixture(&base, &first, &key, base_digest);
            let mut tail = MAGIC.to_vec();
            tail.extend_from_slice(&(first.len() as u64).to_le_bytes());
            tail.extend_from_slice(&base_digest);
            tail.extend_from_slice(&both[first.len()..]);
            let tail_digest = if bad_tail {
                [0; 32]
            } else {
                Sha256::digest(&tail).into()
            };
            write_fixture(&delta, &tail, &key, tail_digest);
            let result = apply_encrypted_log_segment_with_report(
                &base,
                &delta,
                &output,
                &key,
                Default::default(),
            );
            if bad_base || bad_tail {
                assert!(matches!(
                    result,
                    Err(PublicationFailure::NotPublished(error))
                        if error.to_string() == "encrypted archive digest mismatch"
                ));
                assert!(!output.exists());
            } else {
                assert_eq!(result.unwrap(), both.len() as u64);
            }
        }
    }

    #[test]
    fn foreground_write_after_capture_completes_and_is_excluded_from_the_segment() {
        let root = tempfile::tempdir().unwrap();
        let key = [12; 32];
        let limits = FullLogBackupLimits::default();
        for encrypted in [false, true] {
            let fixture = root
                .path()
                .join(if encrypted { "native" } else { "ordinary" });
            std::fs::create_dir(&fixture).unwrap();
            let path = fixture.join("store");
            let store = if encrypted {
                Store::open_encrypted_with_limits(&path, &key, Default::default()).unwrap()
            } else {
                Store::open(&path).unwrap()
            };
            store.put(b"base", b"one").unwrap();
            let base = fixture.join("base");
            store
                .backup_encrypted_detailed(&base, &key, limits)
                .unwrap();
            let start = Store::verify_encrypted_backup(&base, &key, u64::MAX).unwrap();
            store.put(b"captured", b"two").unwrap();
            let delta = fixture.join("delta");
            store
                .export_segment_after_capture(
                    start,
                    &delta,
                    &key,
                    limits,
                    SegmentExtent::EntireSuffix,
                    || {
                        // Deliberately write synchronously. This would deadlock if
                        // capture retained the exclusive writer barrier.
                        store.put(b"later", b"three").unwrap();
                    },
                )
                .unwrap();
            let archive = fixture.join("archive");
            apply_encrypted_log_segment(&base, &delta, &archive, &key, limits).unwrap();
            let restored = fixture.join("restored");
            Store::restore_native_encrypted_detailed(
                &archive,
                &restored,
                &key,
                &key,
                Default::default(),
            )
            .unwrap();
            let follower =
                Store::open_encrypted_with_limits(&restored, &key, Default::default()).unwrap();
            assert_eq!(
                follower.get(b"captured").unwrap().as_deref(),
                Some(b"two".as_slice())
            );
            assert_eq!(follower.get(b"later").unwrap(), None);
            assert_eq!(
                store.get(b"later").unwrap().as_deref(),
                Some(b"three".as_slice())
            );
        }
    }
}
