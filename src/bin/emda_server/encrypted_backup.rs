use database_engine::{FullLogBackupLimits, FullLogRestoreLimits, Store};
use rustix::fs::{Mode, OFlags};
use std::ffi::OsString;
use std::fs::File;
use std::io::{self, Read};
use std::os::unix::fs::MetadataExt;
use std::path::Path;
use zeroize::Zeroizing;

pub fn run(args: &[OsString], restore: bool) -> Result<(), Box<dyn std::error::Error>> {
    let [source, destination, key_path] = args else {
        return Err(io::Error::other("usage: emda-server encrypted-backup|encrypted-restore <source> <destination> <key-file>").into());
    };
    let file = File::from(rustix::fs::open(
        Path::new(key_path),
        OFlags::RDONLY | OFlags::NONBLOCK | OFlags::CLOEXEC | OFlags::NOFOLLOW,
        Mode::empty(),
    )?);
    let meta = file.metadata()?;
    if !meta.is_file()
        || meta.nlink() != 1
        || meta.uid() != rustix::process::geteuid().as_raw()
        || meta.mode() & 0o077 != 0
        || meta.len() != 32
    {
        return Err(io::Error::other(
            "backup key must be a private operator-owned regular file with exactly 32 bytes",
        )
        .into());
    }
    let mut key_file = file;
    let mut key = Zeroizing::new([0; 32]);
    key_file.read_exact(&mut key[..])?;
    if key_file.read(&mut [0])? != 0 {
        return Err(io::Error::other("backup key changed length").into());
    }
    if restore {
        Store::restore_encrypted_detailed(
            source,
            destination,
            &key,
            FullLogRestoreLimits::default(),
        )?;
    } else {
        if !Path::new(source).join("records.log").is_file() {
            return Err(io::Error::other("backup source is missing its store log").into());
        }
        Store::open(source)?.backup_encrypted_detailed(
            destination,
            &key,
            FullLogBackupLimits::default(),
        )?;
    }
    Ok(())
}
