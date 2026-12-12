//! Authenticated full-log backups. Each archive uses a fresh HKDF salt and
//! authenticates its envelope, positional data frames and final log digest.

use super::{
    BackupInfo, FullLogBackupLimits, FullLogRestoreLimits, available_parent_directory,
    check_scan_limit, restore_verified_source,
};
use crate::{directory, log::Log, log_io::LogIo, publication_outcome::Tracker, record, staging};
use aws_lc_rs::{aead, hkdf, rand};
use parking_lot::Mutex;
use sha2::{Digest, Sha256};
use std::fs::File;
use std::io::{self, Write};
use std::path::Path;
use zeroize::Zeroizing;

pub(crate) mod project;
pub(crate) mod segment;

const MAGIC: &[u8; 8] = b"EMDAENC1";
const HEADER: usize = 48;
const TAG: usize = 16;
const CHUNK: u64 = 64 * 1024;
const FOOTER: usize = 32 + TAG;
const MAX_LOG_LEN: u64 = 1 << 40;
const KEY_CONTEXT: &[u8] = b"EMDA full-log backup AES-256-GCM v1";

fn crypto_error() -> io::Error {
    record::invalid_data("encrypted backup authentication or cryptography failed")
}

struct Layout {
    header: [u8; HEADER],
    len: u64,
    chunks: u64,
    footer_offset: u64,
}

impl Layout {
    fn parse(header: [u8; HEADER]) -> io::Result<Self> {
        if &header[..8] != MAGIC {
            return Err(record::invalid_data("unknown encrypted backup format"));
        }
        let len = u64::from_le_bytes(header[40..].try_into().expect("fixed header"));
        if len > MAX_LOG_LEN {
            return Err(record::invalid_data(
                "encrypted backup exceeds 1 TiB log size",
            ));
        }
        let chunks = len.div_ceil(CHUNK);
        let footer_offset = (HEADER + TAG) as u64 + len + chunks * TAG as u64;
        Ok(Self {
            header,
            len,
            chunks,
            footer_offset,
        })
    }

    fn create(len: u64) -> io::Result<Self> {
        let mut header = [0; HEADER];
        header[..8].copy_from_slice(MAGIC);
        rand::fill(&mut header[8..40])
            .map_err(|_| io::Error::other("backup salt generation failed"))?;
        header[40..].copy_from_slice(&len.to_le_bytes());
        Self::parse(header)
    }

    fn file_len(&self) -> u64 {
        self.footer_offset + FOOTER as u64
    }

    fn chunk_len(&self, index: u64) -> usize {
        (self.len - index * CHUNK).min(CHUNK) as usize
    }

    fn key(&self, secret: &[u8; 32]) -> io::Result<aead::LessSafeKey> {
        let salt = hkdf::Salt::new(hkdf::HKDF_SHA256, &self.header[8..40]);
        let prk = salt.extract(secret);
        let info = [KEY_CONTEXT];
        let output = prk
            .expand(&info, hkdf::HKDF_SHA256)
            .map_err(|_| crypto_error())?;
        let mut bytes = Zeroizing::new([0_u8; 32]);
        output.fill(&mut bytes[..]).map_err(|_| crypto_error())?;
        let key =
            aead::UnboundKey::new(&aead::AES_256_GCM, &bytes[..]).map_err(|_| crypto_error())?;
        Ok(aead::LessSafeKey::new(key))
    }

    fn write_frame(
        &self,
        file: &mut File,
        key: &aead::LessSafeKey,
        index: u64,
        buffer: &mut [u8],
    ) -> io::Result<()> {
        let tag = key
            .seal_in_place_separate_tag(nonce(index), aead::Aad::from(&self.header), buffer)
            .map_err(|_| crypto_error())?;
        file.write_all(buffer)?;
        file.write_all(tag.as_ref())
    }

    fn open_frame<'a>(
        &self,
        key: &aead::LessSafeKey,
        index: u64,
        buffer: &'a mut [u8],
    ) -> io::Result<&'a mut [u8]> {
        key.open_in_place(nonce(index), aead::Aad::from(&self.header), buffer)
            .map_err(|_| crypto_error())
    }
}

fn nonce(index: u64) -> aead::Nonce {
    let mut bytes = [0; 12];
    bytes[4..].copy_from_slice(&index.to_be_bytes());
    aead::Nonce::assume_unique_for_key(bytes)
}

struct CachedChunk {
    index: u64,
    buffer: Zeroizing<Vec<u8>>,
}

struct EncryptedLog {
    file: File,
    layout: Layout,
    key: aead::LessSafeKey,
    cached: Mutex<Option<CachedChunk>>,
}

impl EncryptedLog {
    fn open(file: File, secret: &[u8; 32]) -> io::Result<(Self, BackupInfo)> {
        let mut header = [0; HEADER];
        file.read_exact_at(&mut header, 0)?;
        let layout = Layout::parse(header)?;
        if file.metadata()?.len() != layout.file_len() {
            return Err(record::invalid_data("encrypted backup length mismatch"));
        }
        let key = layout.key(secret)?;
        let mut header_tag = [0; TAG];
        file.read_exact_at(&mut header_tag, HEADER as u64)?;
        layout.open_frame(&key, 0, &mut header_tag)?;
        let mut footer = [0; FOOTER];
        file.read_exact_at(&mut footer, layout.footer_offset)?;
        let digest = layout
            .open_frame(&key, u64::MAX, &mut footer)?
            .try_into()
            .expect("fixed footer digest");
        let info = BackupInfo {
            log_len: layout.len,
            digest,
        };
        Ok((
            Self {
                file,
                layout,
                key,
                cached: Mutex::new(None),
            },
            info,
        ))
    }
}

impl LogIo for EncryptedLog {
    fn len(&self) -> io::Result<u64> {
        if self.file.metadata()?.len() != self.layout.file_len() {
            return Err(record::invalid_data("encrypted backup length changed"));
        }
        Ok(self.layout.len)
    }

    fn read_exact_at(&self, mut output: &mut [u8], mut offset: u64) -> io::Result<()> {
        if offset
            .checked_add(output.len() as u64)
            .is_none_or(|end| end > self.layout.len)
        {
            return Err(io::Error::new(
                io::ErrorKind::UnexpectedEof,
                "read exceeds encrypted backup log",
            ));
        }
        let mut cached = self.cached.lock();
        while !output.is_empty() {
            let index = offset / CHUNK;
            if cached.as_ref().is_none_or(|cached| cached.index != index) {
                let mut buffer = Zeroizing::new(vec![0; self.layout.chunk_len(index) + TAG]);
                let physical = (HEADER + TAG) as u64 + index * (CHUNK + TAG as u64);
                self.file.read_exact_at(&mut buffer, physical)?;
                let len = self
                    .layout
                    .open_frame(&self.key, index + 1, &mut buffer)?
                    .len();
                buffer.truncate(len);
                *cached = Some(CachedChunk { index, buffer });
            }
            let chunk = &cached.as_ref().expect("cache populated").buffer;
            let position = (offset % CHUNK) as usize;
            let count = output.len().min(chunk.len() - position);
            output[..count].copy_from_slice(&chunk[position..position + count]);
            output = &mut output[count..];
            offset += count as u64;
        }
        Ok(())
    }

    fn append_all(&self, _bytes: &[u8]) -> io::Result<()> {
        Err(io::Error::new(
            io::ErrorKind::Unsupported,
            "encrypted backup is read-only",
        ))
    }

    fn sync_data(&self) -> io::Result<()> {
        Err(io::Error::new(
            io::ErrorKind::Unsupported,
            "encrypted backup is read-only",
        ))
    }
}

pub(crate) fn create(
    log: &Log,
    destination: &Path,
    limits: FullLogBackupLimits,
    secret: &[u8; 32],
    tracker: &Tracker,
) -> io::Result<()> {
    let parent = available_parent_directory(destination)?;
    create_in(log, destination, parent, limits, secret, tracker)
}

fn create_in(
    log: &Log,
    destination: &Path,
    parent: &Path,
    limits: FullLogBackupLimits,
    secret: &[u8; 32],
    tracker: &Tracker,
) -> io::Result<()> {
    log.verify_witness()?;
    let layout = Layout::create(log.len()?)?;
    if limits
        .max_file_bytes
        .is_some_and(|limit| layout.file_len() > limit)
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "encrypted backup exceeds configured file byte limit",
        ));
    }
    check_scan_limit(
        layout.len.checked_mul(2),
        limits.max_log_scan_bytes,
        "encrypted backup exceeds configured scan byte limit",
    )?;
    let (mut stage, reader, info) = seal_archive(layout, parent, secret, |buffer, offset| {
        log.read_bytes(buffer, offset)
    })?;
    Log::verify_io_digest(Box::new(reader), info.log_len, &info.digest)?;
    tracker.begin_publication();
    stage.publish(destination)?;
    directory::sync_existing(parent)?;
    stage.publication_synchronized();
    Ok(())
}

fn seal_archive(
    layout: Layout,
    parent: &Path,
    secret: &[u8; 32],
    mut read: impl FnMut(&mut [u8], u64) -> io::Result<()>,
) -> io::Result<(staging::Stage, EncryptedLog, BackupInfo)> {
    let key = layout.key(secret)?;
    let (stage, mut file) = staging::Stage::file(parent)?;
    file.write_all(&layout.header)?;
    layout.write_frame(&mut file, &key, 0, &mut [])?;
    let mut digest = Sha256::new();
    let mut buffer = Zeroizing::new(vec![0; CHUNK as usize]);
    for index in 0..layout.chunks {
        let payload = &mut buffer[..layout.chunk_len(index)];
        read(payload, index * CHUNK)?;
        digest.update(&*payload);
        layout.write_frame(&mut file, &key, index + 1, payload)?;
    }
    let mut digest: [u8; 32] = digest.finalize().into();
    let expected = BackupInfo {
        log_len: layout.len,
        digest,
    };
    layout.write_frame(&mut file, &key, u64::MAX, &mut digest)?;
    file.sync_all()?;
    let (reader, info) = EncryptedLog::open(file, secret)?;
    if info != expected {
        return Err(record::invalid_data(
            "encrypted backup differs from copied log",
        ));
    }
    Ok((stage, reader, info))
}

pub(crate) fn verify(source: &Path, secret: &[u8; 32], max_log_bytes: u64) -> io::Result<u64> {
    let file = directory::open_regular_readonly(source, "encrypted backup is not a regular file")?;
    let (reader, info) = EncryptedLog::open(file, secret)?;
    check_scan_limit(
        Some(info.log_len),
        Some(max_log_bytes),
        "encrypted backup exceeds configured verification byte limit",
    )?;
    Log::verify_io_digest(Box::new(reader), info.log_len, &info.digest)?;
    Ok(info.log_len)
}

pub(crate) fn restore(
    source: &Path,
    destination: &Path,
    limits: FullLogRestoreLimits,
    secret: &[u8; 32],
    tracker: &Tracker,
    fresh_v2: bool,
) -> io::Result<()> {
    available_parent_directory(destination)?;
    let file = directory::open_regular_readonly(source, "encrypted backup is not a regular file")?;
    let (reader, info) = EncryptedLog::open(file, secret)?;
    restore_verified_source(
        (&info, limits, fresh_v2),
        destination,
        || Log::verify_io_digest(Box::new(reader), info.log_len, &info.digest),
        directory::sync_existing,
        || {
            tracker.begin_publication();
            Ok(())
        },
        (|_| Ok(()), |_| Ok(()), |_| Ok(())),
    )
}

pub(crate) fn restore_native(
    source: &Path,
    destination: &Path,
    limits: FullLogRestoreLimits,
    archive_key: &[u8; 32],
    store_key: &[u8; 32],
    end: Option<u64>,
    tracker: &Tracker,
) -> io::Result<()> {
    let parent = available_parent_directory(destination)?;
    let file = directory::open_regular_readonly(source, "encrypted backup is not a regular file")?;
    restore_native_reader(
        EncryptedLog::open(file, archive_key)?,
        (destination, parent),
        limits,
        store_key,
        end.map(|log_len| RestorePoint {
            log_len,
            digest: None,
        }),
        tracker,
    )
}

struct RestorePoint {
    log_len: u64,
    digest: Option<[u8; 32]>,
}

fn verify_encrypted_archive_prefix(
    (reader, info): (EncryptedLog, BackupInfo),
    point: Option<RestorePoint>,
) -> io::Result<(Log, [u8; 32])> {
    let source = Log::verify_io_digest(Box::new(reader), info.log_len, &info.digest)?;
    let Some(point) = point else {
        return Ok((source, info.digest));
    };
    if source.is_legacy()
        || point.log_len < crate::witness::LOG_HEADER_SIZE as u64
        || point.log_len > info.log_len
    {
        return Err(record::invalid_data(
            "restore point requires a witnessed record boundary",
        ));
    }
    let mut digest = Sha256::new();
    source.visit_records_with_digest(
        0,
        point.log_len,
        point.log_len,
        &mut digest,
        |_, _| Ok(()),
    )?;
    let digest = digest.finalize().into();
    if point.digest.is_some_and(|expected| expected != digest) {
        return Err(record::invalid_data(
            "restore point is not a prefix of the source",
        ));
    }
    Ok((source, digest))
}

fn restore_native_reader(
    (reader, info): (EncryptedLog, BackupInfo),
    (destination, parent): (&Path, &Path),
    limits: FullLogRestoreLimits,
    store_key: &[u8; 32],
    point: Option<RestorePoint>,
    tracker: &Tracker,
) -> io::Result<()> {
    let mut magic = [0; 8];
    if info.log_len >= magic.len() as u64 {
        reader.read_exact_at(&mut magic, 0)?;
    }
    let legacy = &magic != crate::witness::LOG_MAGIC && &magic != crate::metadata_witness::MAGIC;
    let header_size = crate::witness::LOG_HEADER_SIZE as u64;
    if point
        .as_ref()
        .is_some_and(|point| legacy || point.log_len < header_size || point.log_len > info.log_len)
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "restore point requires a boundary within a witnessed archive",
        ));
    }
    let source_len = point.as_ref().map_or(info.log_len, |point| point.log_len);
    let restored_len = source_len + if legacy { header_size } else { 0 };
    if limits
        .max_log_bytes
        .is_some_and(|limit| restored_len > limit)
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "restored log exceeds configured limit",
        ));
    }
    let verification_passes = if point.is_some() { 2 } else { 1 };
    check_scan_limit(
        source_len
            .checked_mul(verification_passes)
            .and_then(|bytes| bytes.checked_add(info.log_len))
            .and_then(|bytes| bytes.checked_add(restored_len)),
        limits.max_log_scan_bytes,
        "native encrypted restore exceeds configured scan byte limit",
    )?;
    let (source, digest) = verify_encrypted_archive_prefix((reader, info), point)?;
    let mut stage = staging::Stage::directory(parent)?;
    let mut lock = super::StagingLock::create(stage.path())?;
    Log::write_encrypted_restore(stage.path(), &source, source_len, &digest, store_key)?;
    lock.file.sync_all()?;
    directory::sync_existing(stage.path())?;
    lock.release()?;
    tracker.begin_publication();
    stage.publish(destination)?;
    directory::sync_existing(parent)?;
    stage.publication_synchronized();
    Ok(())
}
