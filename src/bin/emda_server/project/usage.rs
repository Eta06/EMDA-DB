mod worker;

use super::{ProjectStorage, VolumeGuard, config_error, request_cpu};
use rustix::fd::AsFd;
use rustix::fs::{AtFlags, CWD, FileType, Mode, OFlags, openat, statat};
use rustix::io::Errno;
use serde::Serialize;
use std::fs::{self, File, Metadata};
use std::io;
use std::os::unix::fs::MetadataExt;
use std::path::Path;

#[derive(PartialEq, Eq)]
struct DirectoryId {
    device: u64,
    inode: u64,
}

pub(super) struct Identity {
    root: DirectoryId,
    project: DirectoryId,
    data: DirectoryId,
    sql: DirectoryId,
}

#[derive(Serialize)]
pub(super) struct Usage {
    data: LogUsage,
    sql: LogUsage,
    volume: Option<VolumeUsage>,
    worker: Option<worker::Usage>,
    #[serde(skip_serializing_if = "Option::is_none")]
    request_cpu: Option<request_cpu::Snapshot>,
    /// Economy data: every file of the data store against its byte quota.
    #[serde(skip_serializing_if = "Option::is_none")]
    economy_data: Option<EconomyUsage>,
}

#[derive(Serialize)]
struct EconomyUsage {
    limit_bytes: u64,
    used_bytes: u64,
    /// Experimental diagnostics while the data is open: the verified index
    /// block cache and the maintenance worker's thread I/O.
    #[serde(skip_serializing_if = "Option::is_none")]
    diagnostics: Option<EconomyDiagnostics>,
}

#[derive(Serialize)]
struct EconomyDiagnostics {
    index_cache_hits: u64,
    index_cache_misses: u64,
    index_cache_bytes: usize,
    index_cache_limit_bytes: usize,
    worker_read_bytes: u64,
    worker_write_bytes: u64,
    worker_merges: u64,
    worker_folds: u64,
}

fn economy_diagnostics(storage: &ProjectStorage) -> Option<EconomyDiagnostics> {
    let state = storage.state.lock();
    let super::Lifecycle::Open(stores) = &state.lifecycle else {
        return None;
    };
    let super::StoreKind::Economy(economy) = &stores.kind else {
        return None;
    };
    let cache = economy.store.checkpoint_memory_status().ok()?.block_cache;
    let worker = economy.worker.as_ref().map(|worker| worker.status());
    Some(EconomyDiagnostics {
        index_cache_hits: cache.hits,
        index_cache_misses: cache.misses,
        index_cache_bytes: cache.cached_bytes,
        index_cache_limit_bytes: cache.limit_bytes,
        worker_read_bytes: worker.as_ref().map_or(0, |w| w.read_bytes),
        worker_write_bytes: worker.as_ref().map_or(0, |w| w.write_bytes),
        worker_merges: worker.as_ref().map_or(0, |w| w.merges),
        worker_folds: worker.as_ref().map_or(0, |w| w.folds),
    })
}

// Regular files under the data directory, including stage directories.
fn tree_bytes(path: &std::path::Path) -> io::Result<u64> {
    let mut total = 0_u64;
    for entry in fs::read_dir(path)? {
        let entry = entry?;
        let meta = fs::symlink_metadata(entry.path())?;
        if meta.is_dir() {
            total = total.saturating_add(tree_bytes(&entry.path())?);
        } else if meta.is_file() {
            total = total.saturating_add(meta.len());
        }
    }
    Ok(total)
}

#[derive(Serialize)]
struct LogUsage {
    records_file_bytes: u64,
    records_allocated_bytes: u64,
    log_limit_bytes: u64,
}

#[derive(Serialize)]
struct VolumeUsage {
    capacity_bytes: u64,
    used_bytes: u64,
    available_bytes: u64,
    limit_bytes: u64,
}

impl Identity {
    pub(super) fn capture(directory: &Path) -> io::Result<Self> {
        let (root, _) = project_path(directory)?;
        Ok(Self {
            root: DirectoryId::from_metadata(&fs::symlink_metadata(root)?)?,
            project: DirectoryId::from_metadata(&fs::symlink_metadata(directory)?)?,
            data: DirectoryId::from_metadata(&fs::symlink_metadata(directory.join("data"))?)?,
            sql: DirectoryId::from_metadata(&fs::symlink_metadata(directory.join("sql"))?)?,
        })
    }

    pub(super) fn measure(
        &self,
        storage: &ProjectStorage,
        single_project: bool,
        request_cpu: Option<&request_cpu::Meter>,
    ) -> io::Result<Usage> {
        let (root_path, name) = project_path(&storage.directory)?;
        let project = {
            let root = self.root.reopen(CWD, root_path)?;
            self.project.reopen(&root, name)?
        };
        let data = measure_log(&self.data.reopen(&project, "data")?, storage.data_log_bytes)?;
        let sql = measure_log(&self.sql.reopen(&project, "sql")?, storage.sql_log_bytes)?;
        Ok(Usage {
            data,
            sql,
            volume: storage
                .volume
                .as_ref()
                .map(|guard| measure_volume(&project, &self.project, guard))
                .transpose()?,
            worker: single_project.then(worker::sample).flatten(),
            request_cpu: request_cpu.map(request_cpu::Meter::snapshot),
            economy_data: storage
                .economy_data_bytes
                .map(|limit_bytes| {
                    Ok::<_, io::Error>(EconomyUsage {
                        limit_bytes,
                        used_bytes: tree_bytes(&storage.directory.join("data"))?,
                        diagnostics: economy_diagnostics(storage),
                    })
                })
                .transpose()?,
        })
    }
}

impl DirectoryId {
    fn reopen(&self, parent: impl AsFd, path: impl rustix::path::Arg) -> io::Result<File> {
        let file = File::from(openat(
            parent,
            path,
            OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::empty(),
        )?);
        if Self::from_metadata(&file.metadata()?)? != *self {
            return Err(config_error("project usage directory identity changed"));
        }
        Ok(file)
    }

    fn from_metadata(stat: &Metadata) -> io::Result<Self> {
        if !stat.is_dir()
            || stat.uid() != rustix::process::geteuid().as_raw()
            || stat.mode() & 0o077 != 0
        {
            return Err(config_error("project usage requires private directories"));
        }
        Ok(Self {
            device: stat.dev(),
            inode: stat.ino(),
        })
    }
}

fn project_path(directory: &Path) -> io::Result<(&Path, &std::ffi::OsStr)> {
    directory
        .parent()
        .zip(directory.file_name())
        .ok_or_else(|| config_error("project usage directory must have a parent"))
}

fn measure_log(directory: &File, log_limit_bytes: u64) -> io::Result<LogUsage> {
    let (records_file_bytes, records_allocated_bytes) =
        match statat(directory, "records.log", AtFlags::SYMLINK_NOFOLLOW) {
            Ok(stat) => {
                if FileType::from_raw_mode(stat.st_mode) != FileType::RegularFile
                    || stat.st_uid != rustix::process::geteuid().as_raw()
                    || stat.st_nlink != 1
                    || stat.st_dev != rustix::fs::fstat(directory)?.st_dev
                {
                    return Err(config_error("invalid project usage log"));
                }
                let length = u64::try_from(stat.st_size)
                    .map_err(|_| config_error("invalid project usage log length"))?;
                let allocated = u64::try_from(stat.st_blocks)
                    .ok()
                    .and_then(|blocks| blocks.checked_mul(512))
                    .ok_or_else(|| config_error("invalid project usage log allocation"))?;
                (length, allocated)
            }
            Err(Errno::NOENT) => {
                for marker in ["store.lock", "commit.state"] {
                    match statat(directory, marker, AtFlags::SYMLINK_NOFOLLOW) {
                        Err(Errno::NOENT) => {}
                        Err(error) => return Err(error.into()),
                        Ok(_) => return Err(config_error("initialized project lost its log")),
                    }
                }
                (0, 0)
            }
            Err(error) => return Err(error.into()),
        };
    Ok(LogUsage {
        records_file_bytes,
        records_allocated_bytes,
        log_limit_bytes,
    })
}

#[cfg(target_os = "linux")]
fn measure_volume(
    project: &File,
    identity: &DirectoryId,
    guard: &VolumeGuard,
) -> io::Result<VolumeUsage> {
    if identity.device != guard.device || rustix::fs::fstatfs(project)?.f_type != 0xef53 {
        return Err(config_error(
            "project usage requires its bounded ext volume",
        ));
    }
    if let Some(uuid) = &guard.luks2_uuid {
        super::verify_luks2_device(guard.device, uuid)?;
    }
    let stats = rustix::fs::fstatvfs(project)?;
    let bytes = |blocks: u64| {
        blocks
            .checked_mul(stats.f_frsize)
            .ok_or_else(|| config_error("invalid project volume block count"))
    };
    let capacity_bytes = bytes(stats.f_blocks)?;
    if capacity_bytes == 0 || capacity_bytes > guard.max_bytes || stats.f_bfree > stats.f_blocks {
        return Err(config_error("invalid project volume capacity"));
    }
    Ok(VolumeUsage {
        capacity_bytes,
        used_bytes: bytes(stats.f_blocks - stats.f_bfree)?,
        available_bytes: bytes(stats.f_bavail)?,
        limit_bytes: guard.max_bytes,
    })
}

#[cfg(not(target_os = "linux"))]
fn measure_volume(
    _project: &File,
    _identity: &DirectoryId,
    _guard: &VolumeGuard,
) -> io::Result<VolumeUsage> {
    Err(config_error("project volume usage requires Linux"))
}
