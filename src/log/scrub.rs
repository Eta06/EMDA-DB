//! Offline physical record check independent of checkpoint selections.
use super::{Log, Witness, reject_preallocated_files};
use crate::{record, store_lock::StoreLock};
use rustix::fs::{Mode, OFlags};
use sha2::{Digest, Sha256};
use std::fs::{self, File, Metadata};
use std::io;
use std::os::unix::fs::MetadataExt;
use std::path::Path;

fn open(path: &Path) -> io::Result<(File, Metadata)> {
    let file = File::from(rustix::fs::open(
        path,
        OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
        Mode::empty(),
    )?);
    let info = file.metadata()?;
    if !info.is_file() || info.nlink() != 1 || info.uid() != rustix::process::geteuid().as_raw() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "expected an owned regular file without additional links",
        ));
    }
    Ok((file, info))
}

fn unchanged(path: &Path, original: &Metadata) -> io::Result<()> {
    let current = fs::symlink_metadata(path)?;
    if current.dev() != original.dev()
        || current.ino() != original.ino()
        || current.len() != original.len()
        || current.ctime() != original.ctime()
        || current.ctime_nsec() != original.ctime_nsec()
    {
        return Err(record::invalid_data(
            "store file changed during verification",
        ));
    }
    Ok(())
}

/// Return physical bytes, operation count (including batch children) and
/// SHA-256. Requires a stopped, private store and stable parent directories.
/// Deliberately does not load, repair, adopt or publish any index or tail.
#[doc(hidden)]
pub fn verify_plain_log(path: &Path, limit: u64) -> io::Result<(u64, u64, [u8; 32])> {
    let (lock, _) = open(&path.join("store.lock"))?;
    fs2::FileExt::try_lock_exclusive(&lock)?;
    let lock = StoreLock::acquired(lock);
    lock.verify_identity(path)?;
    reject_preallocated_files(path)?;
    if crate::reclaim_marker_exists(path)? {
        return Err(record::invalid_data("unresolved reclaim marker"));
    }
    let records = path.join("records.log");
    let state = path.join("commit.state");
    let (file, original) = open(&records)?;
    if original.len() > limit {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "log exceeds verification limit",
        ));
    }
    let (anchor, anchor_info) = open(&state)?;
    let (log, end) = Log::open_witnessed_view(file, |id| Witness::from_io(Box::new(anchor), id))?;
    if end != original.len() {
        return Err(record::invalid_data("log has an unwitnessed tail"));
    }
    let mut hash = Sha256::new();
    let mut operations = 0u64;
    log.visit_records_with_digest(0, end, end, &mut hash, |_, _| {
        operations += 1;
        Ok(())
    })?;
    log.verify_witness()?;
    unchanged(&records, &original)?;
    unchanged(&state, &anchor_info)?;
    lock.verify_identity(path)?;
    drop(log);
    lock.release()?;
    Ok((end, operations, hash.finalize().into()))
}
