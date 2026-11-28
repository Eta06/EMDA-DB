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
        let destination = destination.as_ref();
        publication_outcome::track(|tracker| {
            let parent = available_parent_directory(destination)?;
            self.backup_using(destination, |log, destination| {
                log.verify_witness()?;
                let end = log.len()?;
                if log.is_legacy() || start < crate::witness::LOG_HEADER_SIZE as u64 || start >= end
                {
                    return Err(record::invalid_data(
                        "segment requires an earlier witnessed boundary",
                    ));
                }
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
                        out[..count]
                            .copy_from_slice(&header[offset as usize..offset as usize + count]);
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
                Ok(())
            })
        })
    }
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
        verify_blob(&base, &old)?;
        verify_blob(&delta, &tail)?;
        let (mut stage, reader, result) = seal_archive(layout, parent, key, |out, offset| {
            let old_count = (out.len() as u64).min(start.saturating_sub(offset)) as usize;
            if old_count > 0 {
                base.read_exact_at(&mut out[..old_count], offset)?;
            }
            if old_count < out.len() {
                delta.read_exact_at(
                    &mut out[old_count..],
                    META + offset + old_count as u64 - start,
                )?;
            }
            Ok(())
        })?;
        Log::verify_io_digest(Box::new(reader), result.log_len, &result.digest)?;
        tracker.begin_publication();
        stage.publish(destination)?;
        directory::sync_existing(parent)?;
        stage.publication_synchronized();
        Ok(())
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
