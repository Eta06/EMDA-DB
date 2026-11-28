//! Drain and durably close the mutating lane of a KV shard.

use crate::protocol::Failure;
use parking_lot::{MappedRwLockReadGuard, RwLock, RwLockReadGuard};
use rustix::fs::{Mode, OFlags};
use std::fs::File;
use std::io::{self, Read, Write};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::time::Instant;

const MARKER: &str = "kv-writes-frozen";

pub struct Gate {
    marker: PathBuf,
    point: RwLock<Option<FreezePoint>>,
}

#[derive(Clone, Copy, PartialEq, Eq)]
struct FreezePoint {
    id: [u8; 32],
    checkpoint: [u8; 32],
}

impl Gate {
    pub fn load(directory: &Path) -> io::Result<Self> {
        let marker = directory.join(MARKER);
        let point = read_marker(&marker)?.map(|(_, point)| point);
        Ok(Self {
            marker,
            point: RwLock::new(point),
        })
    }

    pub fn admit(&self, deadline: Instant) -> Result<MappedRwLockReadGuard<'_, ()>, Failure> {
        let guard = self
            .point
            .try_read_until(deadline)
            .ok_or(Failure::Timeout)?;
        if guard.is_some() {
            return Err(Failure::WriteFrozen);
        }
        Ok(RwLockReadGuard::map(guard, |_| &()))
    }

    pub fn state(&self) -> &'static str {
        self.point.try_read().map_or("freezing", |id| {
            if id.is_some() { "frozen" } else { "accepting" }
        })
    }

    pub fn freeze<T>(
        &self,
        id: [u8; 32],
        deadline: Instant,
        capture: impl FnOnce() -> io::Result<(T, [u8; 32])>,
    ) -> io::Result<T> {
        let mut state = self
            .point
            .try_write_until(deadline)
            .ok_or_else(|| io::Error::new(io::ErrorKind::TimedOut, "KV writes did not drain"))?;
        if id == [0; 32] || state.is_some_and(|prior| prior.id != id) {
            return Err(io::Error::other(
                "KV shard is bound to a different freeze transition",
            ));
        }
        crate::remaining(deadline)?;
        let (receipt, checkpoint) = capture()?;
        let point = FreezePoint { id, checkpoint };
        if state.is_some_and(|prior| prior != point) {
            return Err(io::Error::other(
                "KV shard checkpoint changed after freezing",
            ));
        }
        crate::remaining(deadline)?;
        // If publication fails ambiguously, the live process must not reopen
        // its write lane. A restart loads the durable marker when it exists.
        *state = Some(point);
        persist_marker(&self.marker, point)?;
        Ok(receipt)
    }
}

fn read_marker(path: &Path) -> io::Result<Option<(File, FreezePoint)>> {
    let mut file = match rustix::fs::open(
        path,
        OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
        Mode::empty(),
    ) {
        Ok(fd) => File::from(fd),
        Err(rustix::io::Errno::NOENT) => return Ok(None),
        Err(error) => return Err(error.into()),
    };
    let info = file.metadata()?;
    let mut id = [0; 32];
    let mut checkpoint = [0; 32];
    if !info.is_file()
        || info.nlink() != 1
        || info.mode() & 0o077 != 0
        || info.uid() != rustix::process::geteuid().as_raw()
        || info.len() != (id.len() + checkpoint.len()) as u64
    {
        return Err(io::Error::other("KV freeze marker is invalid"));
    }
    file.read_exact(&mut id)?;
    file.read_exact(&mut checkpoint)?;
    if id == [0; 32] {
        return Err(io::Error::other(
            "KV freeze marker has an invalid transition",
        ));
    }
    Ok(Some((file, FreezePoint { id, checkpoint })))
}

fn persist_marker(path: &Path, point: FreezePoint) -> io::Result<()> {
    let parent = path
        .parent()
        .expect("freeze marker has a project directory");
    if let Some((file, observed)) = read_marker(path)? {
        if observed != point {
            return Err(io::Error::other(
                "KV freeze marker has a different checkpoint",
            ));
        }
        file.sync_all()?;
    } else {
        let mut file = tempfile::NamedTempFile::new_in(parent)?;
        file.write_all(&point.id)?;
        file.write_all(&point.checkpoint)?;
        file.as_file().sync_all()?;
        file.persist_noclobber(path)
            .map_err(|failure| failure.error)?;
    }
    File::open(parent)?.sync_all()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    #[test]
    fn admitted_writer_drains_before_a_durable_freeze_can_capture() {
        let directory = tempfile::tempdir().unwrap();
        let gate = Gate::load(directory.path()).unwrap();
        let deadline = || Instant::now() + Duration::from_secs(2);
        let writer = gate.admit(deadline()).unwrap();
        let transition = [7; 32];
        // An expired contender cannot capture or record a partial freeze.
        let error = gate
            .freeze::<()>(transition, Instant::now(), || {
                panic!("write was still admitted")
            })
            .unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::TimedOut);
        drop(writer);
        assert!(!directory.path().join(MARKER).exists());
        assert_eq!(
            gate.freeze(transition, deadline(), || Ok((5, [3; 32])))
                .unwrap(),
            5
        );
        let reopened = Gate::load(directory.path()).unwrap();
        assert!(matches!(
            reopened.admit(deadline()),
            Err(Failure::WriteFrozen)
        ));
        assert!(
            reopened
                .freeze([8; 32], deadline(), || Ok((3, [3; 32])))
                .is_err()
        );
        assert_eq!(
            reopened
                .freeze(transition, deadline(), || Ok((5, [3; 32])))
                .unwrap(),
            5
        );
    }
}
