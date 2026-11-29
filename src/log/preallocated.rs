//! Preallocated log and independently synchronized commit boundary.
use super::{Log, LogIo, PREALLOCATED_BOUNDARY, PREALLOCATED_RECORDS, ValueLocation, entry_exists};
use crate::StoreRecoveryLimits;
use crate::witness::{self, LOG_HEADER_SIZE, WITNESS_SIZE, Witness, WitnessIo};
use crate::{metadata_witness, record};
use std::collections::BTreeMap;
use std::fs::{File, OpenOptions};
use std::io::{self, IoSlice};
use std::os::unix::fs::{FileExt, MetadataExt};
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{Receiver, SyncSender, sync_channel};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};

const GROWTH: u64 = 256 << 10;
const WITNESS_CAPACITY: u64 = 4096;

struct FixedLog {
    max_bytes: u64,
    file: Arc<File>,
    logical_end: AtomicU64,
    capacity: AtomicU64,
}

impl FixedLog {
    fn range(&self, bytes: usize) -> io::Result<(u64, u64)> {
        let offset = self.len()?;
        let end = offset
            .checked_add(bytes as u64)
            .filter(|&end| end <= self.max_bytes)
            .ok_or_else(|| io::Error::other("preallocated log capacity exceeded"))?;
        let capacity = self.capacity.load(Ordering::Acquire);
        let metadata = self.file.metadata()?;
        if metadata.len() != capacity || metadata.nlink() != 1 {
            return Err(record::invalid_data(
                "preallocated log physical size changed",
            ));
        }
        if end > capacity {
            let required = (end.div_ceil(GROWTH) * GROWTH).min(self.max_bytes);
            // The commit sync persists the initialized bytes and the size.
            initialize_bytes(&self.file, capacity, required)?;
            self.capacity.store(required, Ordering::Release);
        }
        Ok((offset, end))
    }
}

impl LogIo for FixedLog {
    fn len(&self) -> io::Result<u64> {
        Ok(self.logical_end.load(Ordering::Acquire))
    }

    fn read_exact_at(&self, buffer: &mut [u8], offset: u64) -> io::Result<()> {
        FileExt::read_exact_at(self.file.as_ref(), buffer, offset)
    }

    fn append_all(&self, bytes: &[u8]) -> io::Result<()> {
        let (offset, end) = self.range(bytes.len())?;
        FileExt::write_all_at(self.file.as_ref(), bytes, offset)?;
        self.logical_end.store(end, Ordering::Release);
        Ok(())
    }

    fn append_vectored(&self, mut buffers: &mut [IoSlice<'_>]) -> io::Result<()> {
        let (mut offset, end) = self.range(buffers.iter().map(|b| b.len()).sum())?;
        while !buffers.is_empty() {
            match rustix::io::pwritev(&self.file, buffers, offset) {
                Ok(0) => return Err(io::ErrorKind::WriteZero.into()),
                Ok(count) => {
                    offset += count as u64;
                    IoSlice::advance_slices(&mut buffers, count);
                }
                Err(rustix::io::Errno::INTR) => {}
                Err(error) => return Err(error.into()),
            }
        }
        self.logical_end.store(end, Ordering::Release);
        Ok(())
    }

    fn sync_data(&self) -> io::Result<()> {
        sync_data(&self.file)
    }
}

fn sync_data(file: &File) -> io::Result<()> {
    loop {
        match file.sync_data() {
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            result => return result,
        }
    }
}

struct ParallelWitness {
    marker: File,
    request: Option<SyncSender<()>>,
    done: Mutex<Receiver<io::Result<()>>>,
    worker: Option<JoinHandle<()>>,
}

impl ParallelWitness {
    fn new(marker: File, log: Arc<File>) -> io::Result<Self> {
        let (request, scheduled) = sync_channel(1);
        let (acknowledge, done) = sync_channel(1);
        let worker = thread::Builder::new()
            .name("preallocated-log-sync".into())
            .spawn(move || {
                while scheduled.recv().is_ok() {
                    if acknowledge.send(sync_data(&log)).is_err() {
                        break;
                    }
                }
            })?;
        Ok(Self {
            marker,
            request: Some(request),
            done: Mutex::new(done),
            worker: Some(worker),
        })
    }
}

impl Drop for ParallelWitness {
    fn drop(&mut self) {
        self.request.take();
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}

impl WitnessIo for ParallelWitness {
    fn len(&self) -> io::Result<u64> {
        let metadata = self.marker.metadata()?;
        if metadata.len() != WITNESS_CAPACITY || metadata.nlink() != 1 {
            return Err(record::invalid_data(
                "preallocated witness physical size changed",
            ));
        }
        Ok(WITNESS_SIZE as u64)
    }

    fn read_exact_at(&self, bytes: &mut [u8], offset: u64) -> io::Result<()> {
        FileExt::read_exact_at(&self.marker, bytes, offset)
    }

    fn write_all_at(&self, bytes: &[u8], offset: u64) -> io::Result<()> {
        FileExt::write_all_at(&self.marker, bytes, offset)
    }

    fn sync_data(&self) -> io::Result<()> {
        let receiver = self
            .done
            .lock()
            .map_err(|_| io::Error::other("sync worker poisoned"))?;
        self.request
            .as_ref()
            .expect("live sync worker")
            .send(())
            .map_err(|_| io::Error::other("sync worker closed"))?;
        let marker = sync_data(&self.marker);
        let data = receiver
            .recv()
            .map_err(|_| io::Error::other("sync result missing"))?;
        data.and(marker)
    }
}

fn open_regular(path: &Path, create: bool) -> io::Result<File> {
    use std::os::unix::fs::OpenOptionsExt;
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .create_new(create)
        .custom_flags((rustix::fs::OFlags::NOFOLLOW | rustix::fs::OFlags::NONBLOCK).bits() as i32)
        .open(path)?;
    let metadata = file.metadata()?;
    if !metadata.is_file() || metadata.nlink() != 1 {
        return Err(record::invalid_data(
            "preallocated store requires a regular unshared file",
        ));
    }
    Ok(file)
}

fn initialize_bytes(file: &File, mut start: u64, end: u64) -> io::Result<()> {
    let bytes = [0; 64 * 1024];
    while start < end {
        let size = (end - start).min(bytes.len() as u64) as usize;
        FileExt::write_all_at(file, &bytes[..size], start)?;
        start += size as u64;
    }
    Ok(())
}

fn initialized(path: &Path, capacity: u64) -> io::Result<File> {
    let file = open_regular(path, true)?;
    initialize_bytes(&file, 0, capacity)?;
    Ok(file)
}

// Discover the logical end after the independent witness. Only the actual
// recovery parser may accept the records and confirm the pending tail.
fn discover_end(file: &File, boundary: u64, capacity: u64) -> io::Result<u64> {
    let mut position = boundary;
    let mut header = [0; record::HEADER_SIZE];
    while capacity - position >= header.len() as u64 {
        FileExt::read_exact_at(file, &mut header, position)?;
        if header.iter().all(|&byte| byte == 0) {
            break;
        }
        position = position
            .checked_add(record::Header::parse(&header)?.record_len())
            .filter(|&end| end <= capacity)
            .ok_or_else(|| record::invalid_data("incomplete preallocated record"))?;
    }
    let end = position;
    let mut bytes = [0; 64 * 1024];
    while position < capacity {
        let len = (capacity - position).min(bytes.len() as u64) as usize;
        FileExt::read_exact_at(file, &mut bytes[..len], position)?;
        if bytes[..len].iter().any(|&byte| byte != 0) {
            return Err(record::invalid_data(
                "nonzero bytes after preallocated log end",
            ));
        }
        position += len as u64;
    }
    Ok(end)
}

impl Log {
    pub(crate) fn open_preallocated(
        directory: &Path,
        initialize: bool,
        initial_bytes: u64,
        max_bytes: u64,
    ) -> io::Result<(Log, BTreeMap<Vec<u8>, ValueLocation>)> {
        if entry_exists(&directory.join("records.log"))? {
            return Err(io::Error::new(
                io::ErrorKind::Unsupported,
                "existing standard log cannot be opened as preallocated",
            ));
        }
        let log_path = directory.join(PREALLOCATED_RECORDS);
        let marker_path = directory.join(PREALLOCATED_BOUNDARY);
        let anchor_path = directory.join("commit.state");
        let mut header = [0; LOG_HEADER_SIZE];
        let (file, marker) = if initialize {
            for path in [&log_path, &marker_path, &anchor_path] {
                if entry_exists(path)? {
                    return Err(record::invalid_data(
                        "preallocated store is missing its lock file",
                    ));
                }
            }
            let file = initialized(&log_path, initial_bytes)?;
            let marker = initialized(&marker_path, WITNESS_CAPACITY)?;
            header = witness::new_header()?;
            let id = witness::parse_header(&header)?;
            metadata_witness::mark_header(&mut header);
            FileExt::write_all_at(&file, &header, 0)?;
            FileExt::write_all_at(&marker, &witness::encode(&id, LOG_HEADER_SIZE as u64), 0)?;
            file.sync_all()?;
            marker.sync_all()?;
            Witness::create_with_hook(directory, id, LOG_HEADER_SIZE as u64, |_| Ok(()))?;
            (file, marker)
        } else {
            let file = open_regular(&log_path, false)?;
            let marker = open_regular(&marker_path, false)?;
            FileExt::read_exact_at(&file, &mut header, 0)?;
            (file, marker)
        };
        let id = metadata_witness::parse_header(&header)?;
        let (anchor, anchor_end) =
            Witness::from_io(Box::new(open_regular(&anchor_path, false)?), id)?;
        if anchor_end != LOG_HEADER_SIZE as u64 {
            return Err(record::invalid_data(
                "invalid preallocated log identity anchor",
            ));
        }
        let capacity = file.metadata()?.len();
        if capacity > max_bytes {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "existing preallocated log exceeds configured limit",
            ));
        }
        let file = Arc::new(file);
        let (witness, boundary) = Witness::from_io(
            Box::new(ParallelWitness::new(marker, Arc::clone(&file))?),
            id,
        )?;
        if !(LOG_HEADER_SIZE as u64..=capacity).contains(&boundary) {
            return Err(record::invalid_data("invalid preallocated boundary"));
        }
        let end = discover_end(&file, boundary, capacity)?;
        let recovery_file = Arc::clone(&file);
        let (mut log, index, replayed_end) = Self::from_parts(
            Box::new(FixedLog {
                max_bytes,
                file,
                logical_end: AtomicU64::new(end),
                capacity: AtomicU64::new(capacity),
            }),
            Some(id),
            Some(witness),
            Some(boundary),
            true,
            (StoreRecoveryLimits::default(), None),
            None,
        )?;
        log.anchor = Some(anchor);
        log.adopt_replayed_tail(
            Some(boundary),
            replayed_end,
            || {
                if recovery_file.metadata()?.len() != capacity {
                    return Err(record::invalid_data(
                        "preallocated capacity changed during recovery",
                    ));
                }
                Ok(())
            },
            None,
        )?;
        Ok((log, index))
    }
}
