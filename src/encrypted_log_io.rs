//! Authenticated storage for the ordinary append-only log and its witness.
use crate::log_io::LogIo;
use crate::record;
use crate::witness::{WITNESS_SIZE, WitnessIo};
use aws_lc_rs::{aead, hkdf, rand};
use parking_lot::RwLock;
use std::fs::{File, OpenOptions};
use std::io::{self, Write};
use std::os::unix::fs::{FileExt, MetadataExt, OpenOptionsExt};
use std::path::Path;
use zeroize::Zeroizing;

pub(crate) const MAGIC: &[u8; 8] = b"EMDALAE1";
const CHECKPOINT_MAGIC: &[u8; 8] = b"EMDACPE1";
const HEADER: usize = 40;
const CHUNK: usize = 64 * 1024;
const MAX_FRAMES: usize = 1_000_000;
const NONCE: usize = 12;
const TAG: usize = 16;
const FRAME_PREFIX: usize = 4 + NONCE;
const MARKER_SIZE: usize = NONCE + WITNESS_SIZE + TAG;

pub(crate) struct EncryptedLogIo {
    file: File,
    key: aead::LessSafeKey,
    state: RwLock<State>,
}

struct State {
    frames: Vec<Frame>,
    end: u64,
    disk_end: u64,
}

struct Frame {
    logical: u64,
    physical: u64,
    len: usize,
}

fn crypto_error() -> io::Error {
    record::invalid_data("encrypted live store authentication or cryptography failed")
}

fn derive_key(salt: &[u8], master: &[u8; 32], info: &[u8]) -> io::Result<aead::LessSafeKey> {
    let salt = hkdf::Salt::new(hkdf::HKDF_SHA256, salt);
    let prk = salt.extract(master);
    let context = [info];
    let derived = prk
        .expand(&context, hkdf::HKDF_SHA256)
        .map_err(|_| crypto_error())?;
    let mut key = Zeroizing::new([0; 32]);
    derived.fill(&mut key[..]).map_err(|_| crypto_error())?;
    let key = aead::UnboundKey::new(&aead::AES_256_GCM, &key[..]).map_err(|_| crypto_error())?;
    Ok(aead::LessSafeKey::new(key))
}

fn open_file(path: &Path, create: bool, append: bool) -> io::Result<File> {
    let file = OpenOptions::new()
        .read(true)
        .write(!append)
        .append(append)
        .create_new(create)
        .mode(0o600)
        .custom_flags((rustix::fs::OFlags::NOFOLLOW | rustix::fs::OFlags::NONBLOCK).bits() as i32)
        .open(path)?;
    let meta = file.metadata()?;
    if !meta.is_file() || meta.nlink() != 1 {
        return Err(record::invalid_data(
            "encrypted store files must be regular and singly linked",
        ));
    }
    Ok(file)
}

impl EncryptedLogIo {
    pub(crate) fn open(
        path: &Path,
        create: bool,
        master: &[u8; 32],
        max_log_bytes: Option<u64>,
    ) -> io::Result<(Self, aead::LessSafeKey)> {
        let file = open_file(path, create, true)?;
        Self::open_format(file, create, master, max_log_bytes, MAGIC)
    }

    pub(crate) fn checkpoint(file: File, create: bool, master: &[u8; 32]) -> io::Result<Self> {
        Self::open_format(file, create, master, None, CHECKPOINT_MAGIC).map(|(file, _)| file)
    }

    fn open_format(
        mut file: File,
        create: bool,
        master: &[u8; 32],
        max_log_bytes: Option<u64>,
        magic: &[u8; 8],
    ) -> io::Result<(Self, aead::LessSafeKey)> {
        let mut header = [0; HEADER];
        if create {
            header[..8].copy_from_slice(magic);
            rand::fill(&mut header[8..]).map_err(|_| crypto_error())?;
            file.write_all(&header)?;
        } else {
            FileExt::read_exact_at(&file, &mut header, 0)?;
            if &header[..8] != magic {
                return Err(record::invalid_data("unexpected encrypted file format"));
            }
        }
        let context: &[u8] = if magic == MAGIC {
            b"EMDA live log AES-GCM v1"
        } else {
            b"EMDA checkpoint AES-GCM v1"
        };
        let key = derive_key(&header[8..], master, context)?;
        let marker_key = derive_key(&header[8..], master, b"EMDA live marker AES-GCM v1")?;
        let length = file.metadata()?.len();
        let mut state = State {
            frames: Vec::new(),
            end: 0,
            disk_end: HEADER as u64,
        };
        while state.disk_end < length {
            let mut prefix = [0; FRAME_PREFIX];
            FileExt::read_exact_at(&file, &mut prefix, state.disk_end)?;
            let len = u32::from_le_bytes(prefix[..4].try_into().expect("frame length")) as usize;
            if !(1..=CHUNK).contains(&len) || state.frames.len() == MAX_FRAMES {
                return Err(record::invalid_data(
                    "encrypted live log framing or frame limit",
                ));
            }
            let next = state.disk_end + (FRAME_PREFIX + len + TAG) as u64;
            if next > length {
                return Err(record::invalid_data("truncated encrypted live log frame"));
            }
            if max_log_bytes.is_some_and(|limit| state.end + len as u64 > limit) {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidInput,
                    "encrypted live log exceeds configured byte limit",
                ));
            }
            state.push(len);
        }
        Ok((
            Self {
                file,
                key,
                state: RwLock::new(state),
            },
            marker_key,
        ))
    }
}

impl State {
    fn push(&mut self, len: usize) {
        self.frames.push(Frame {
            logical: self.end,
            physical: self.disk_end,
            len,
        });
        self.end += len as u64;
        self.disk_end += (FRAME_PREFIX + len + TAG) as u64;
    }
}

impl LogIo for EncryptedLogIo {
    fn is_encrypted(&self) -> bool {
        true
    }

    fn len(&self) -> io::Result<u64> {
        let state = self.state.read();
        if self.file.metadata()?.len() != state.disk_end {
            return Err(record::invalid_data("encrypted log length changed"));
        }
        Ok(state.end)
    }

    fn read_exact_at(&self, mut output: &mut [u8], mut offset: u64) -> io::Result<()> {
        let state = self.state.read();
        if offset
            .checked_add(output.len() as u64)
            .is_none_or(|end| end > state.end)
        {
            return Err(io::Error::new(
                io::ErrorKind::UnexpectedEof,
                "encrypted log read exceeds end",
            ));
        }
        let mut buffer = Zeroizing::new(Vec::new());
        let mut frame_index = state
            .frames
            .partition_point(|frame| frame.logical <= offset)
            .saturating_sub(1);
        while !output.is_empty() {
            let frame = &state.frames[frame_index];
            buffer.resize(FRAME_PREFIX + frame.len + TAG, 0);
            FileExt::read_exact_at(&self.file, &mut buffer, frame.physical)?;
            let (prefix, data) = buffer.split_at_mut(FRAME_PREFIX);
            if prefix[..4] != (frame.len as u32).to_le_bytes() {
                return Err(record::invalid_data("encrypted log frame changed length"));
            }
            let nonce =
                aead::Nonce::try_assume_unique_for_key(&prefix[4..]).map_err(|_| crypto_error())?;
            let clear = self
                .key
                .open_in_place(nonce, aead::Aad::from(frame.logical.to_le_bytes()), data)
                .map_err(|_| crypto_error())?;
            let start = (offset - frame.logical) as usize;
            let count = (clear.len() - start).min(output.len());
            output[..count].copy_from_slice(&clear[start..start + count]);
            output = &mut output[count..];
            offset += count as u64;
            frame_index += 1;
        }
        Ok(())
    }

    fn append_all(&self, bytes: &[u8]) -> io::Result<()> {
        let mut state = self.state.write();
        let frames = bytes.len().div_ceil(CHUNK);
        if frames > MAX_FRAMES - state.frames.len() {
            return Err(io::Error::other("encrypted live log frame limit reached"));
        }
        if self.file.metadata()?.len() != state.disk_end {
            return Err(record::invalid_data(
                "encrypted log length changed before append",
            ));
        }
        let mut frame = Zeroizing::new(Vec::with_capacity(FRAME_PREFIX + CHUNK + TAG));
        let mut file = &self.file;
        for chunk in bytes.chunks(CHUNK) {
            frame.clear();
            frame.extend_from_slice(&(chunk.len() as u32).to_le_bytes());
            let mut random = [0; NONCE];
            rand::fill(&mut random).map_err(|_| crypto_error())?;
            frame.extend_from_slice(&random);
            frame.extend_from_slice(chunk);
            let tag = self
                .key
                .seal_in_place_separate_tag(
                    aead::Nonce::assume_unique_for_key(random),
                    aead::Aad::from(state.end.to_le_bytes()),
                    &mut frame[FRAME_PREFIX..],
                )
                .map_err(|_| crypto_error())?;
            frame.extend_from_slice(tag.as_ref());
            file.write_all(&frame)?;
            state.push(chunk.len());
        }
        Ok(())
    }

    fn sync_data(&self) -> io::Result<()> {
        sync_file(&self.file)
    }
}

pub(crate) struct EncryptedMarker {
    file: File,
    key: aead::LessSafeKey,
}

impl EncryptedMarker {
    pub(crate) fn open(path: &Path, key: aead::LessSafeKey, create: bool) -> io::Result<Self> {
        let file = open_file(path, create, false)?;
        Ok(Self { file, key })
    }
}

impl WitnessIo for EncryptedMarker {
    fn len(&self) -> io::Result<u64> {
        if self.file.metadata()?.len() != MARKER_SIZE as u64 {
            return Err(record::invalid_data("encrypted witness has wrong length"));
        }
        Ok(WITNESS_SIZE as u64)
    }

    fn read_exact_at(&self, bytes: &mut [u8], offset: u64) -> io::Result<()> {
        let start = usize::try_from(offset).map_err(|_| crypto_error())?;
        let end = start.checked_add(bytes.len()).ok_or_else(crypto_error)?;
        let marker = self.read_marker()?;
        bytes.copy_from_slice(marker.get(start..end).ok_or_else(crypto_error)?);
        Ok(())
    }

    fn read_marker(&self) -> io::Result<[u8; WITNESS_SIZE]> {
        self.len()?;
        let mut buffer = [0; MARKER_SIZE];
        FileExt::read_exact_at(&self.file, &mut buffer, 0)?;
        let (nonce, payload) = buffer.split_at_mut(NONCE);
        let nonce = aead::Nonce::try_assume_unique_for_key(nonce).map_err(|_| crypto_error())?;
        let marker = self
            .key
            .open_in_place(nonce, aead::Aad::empty(), payload)
            .map_err(|_| crypto_error())?;
        Ok(marker.try_into().expect("fixed witness length"))
    }

    fn write_all_at(&self, bytes: &[u8], offset: u64) -> io::Result<()> {
        if offset != 0 || bytes.len() != WITNESS_SIZE {
            return Err(record::invalid_data("invalid encrypted witness write"));
        }
        let mut nonce = [0; NONCE];
        rand::fill(&mut nonce).map_err(|_| crypto_error())?;
        let mut buffer = [0; MARKER_SIZE];
        buffer[..NONCE].copy_from_slice(&nonce);
        buffer[NONCE..NONCE + WITNESS_SIZE].copy_from_slice(bytes);
        let tag = self
            .key
            .seal_in_place_separate_tag(
                aead::Nonce::assume_unique_for_key(nonce),
                aead::Aad::empty(),
                &mut buffer[NONCE..NONCE + WITNESS_SIZE],
            )
            .map_err(|_| crypto_error())?;
        buffer[NONCE + WITNESS_SIZE..].copy_from_slice(tag.as_ref());
        FileExt::write_all_at(&self.file, &buffer, 0)
    }

    fn sync_data(&self) -> io::Result<()> {
        sync_file(&self.file)
    }
}

#[cfg(target_os = "macos")]
fn sync_file(file: &File) -> io::Result<()> {
    crate::log_io::macos_sync::fullfsync(file)
}

#[cfg(not(target_os = "macos"))]
fn sync_file(file: &File) -> io::Result<()> {
    file.sync_all()
}
