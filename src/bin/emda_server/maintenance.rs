use crate::{encrypted_backup, project, read_json_file};
use serde::Deserialize;
use std::ffi::{OsStr, OsString};
use std::fs::{self, DirBuilder};
use std::io;
use std::os::unix::fs::{DirBuilderExt, MetadataExt};
use std::path::{Path, PathBuf};

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Store {
    Data,
    Sql,
}

#[derive(Deserialize)]
#[serde(tag = "operation", rename_all = "snake_case", deny_unknown_fields)]
enum Job {
    Backup {
        max_file_bytes: u64,
        max_log_scan_bytes: u64,
    },
    Restore {
        max_log_bytes: u64,
        max_log_scan_bytes: u64,
    },
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    store: Store,
    name: String,
    job: Job,
}

pub fn run(args: &[OsString]) -> Result<(), Box<dyn std::error::Error>> {
    let [config, request, archive_key] = args else {
        return Err(io::Error::other(
            "usage: emda-server project-maintenance <worker-config> <job.json> <archive-key>",
        )
        .into());
    };
    let request: Request = read_json_file(Path::new(request))?;
    project::validate_id(&request.name)?;
    let config: project::Config = read_json_file(Path::new(config))?;
    let (volume, store_key) = config.maintenance_volume()?;
    let dev = volume.metadata()?.dev();
    let archives = private_child(&volume, "archives", dev)?;
    let store = match request.store {
        Store::Data => "data",
        Store::Sql => "sql",
    };
    let archive = archives.join(format!("{store}-{}.emda", request.name));
    let (command, source, destination, limit_flag, limit, scan) = match request.job {
        Job::Backup {
            max_file_bytes,
            max_log_scan_bytes,
        } => (
            "encrypted-backup",
            volume.join(store),
            archive,
            "--max-file-bytes",
            max_file_bytes,
            max_log_scan_bytes,
        ),
        Job::Restore {
            max_log_bytes,
            max_log_scan_bytes,
        } => {
            let meta = archive.symlink_metadata()?;
            if !meta.is_file()
                || meta.uid() != rustix::process::geteuid().as_raw()
                || meta.mode() & 0o077 != 0
                || meta.nlink() != 1
                || meta.dev() != dev
            {
                return Err(io::Error::other("archive is outside the project boundary").into());
            }
            let recovery = private_child(&volume, "recovery", dev)?;
            (
                "encrypted-restore",
                archive,
                recovery.join(format!("{store}-{}", request.name)),
                "--max-log-bytes",
                max_log_bytes,
                max_log_scan_bytes,
            )
        }
    };
    let mut options = vec![
        source.into_os_string(),
        destination.into_os_string(),
        archive_key.clone(),
        limit_flag.into(),
        limit.to_string().into(),
        "--max-log-scan-bytes".into(),
        scan.to_string().into(),
    ];
    if let Some(key) = store_key {
        options.extend([
            OsString::from("--store-key-file"),
            key.as_os_str().to_owned(),
        ]);
    }
    encrypted_backup::run(&options, OsStr::new(command))
}

fn private_child(root: &Path, name: &str, device: u64) -> io::Result<PathBuf> {
    let path = root.join(name);
    match DirBuilder::new().mode(0o700).create(&path) {
        Ok(()) => fs::File::open(root)?.sync_all()?,
        Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {}
        Err(error) => return Err(error),
    }
    let meta = path.symlink_metadata()?;
    if !meta.is_dir()
        || meta.uid() != rustix::process::geteuid().as_raw()
        || meta.mode() & 0o077 != 0
        || meta.dev() != device
    {
        return Err(io::Error::other(
            "maintenance directory is outside the project boundary",
        ));
    }
    Ok(path)
}
