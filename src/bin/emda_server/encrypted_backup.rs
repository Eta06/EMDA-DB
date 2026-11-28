use database_engine::{FullLogBackupLimits, FullLogRestoreLimits, Store};
use rustix::fs::{Mode, OFlags};
use std::ffi::{OsStr, OsString};
use std::fs::File;
use std::io::{self, Read};
use std::os::unix::fs::MetadataExt;
use std::path::Path;
use zeroize::Zeroizing;

pub fn run(args: &[OsString], command: &OsStr) -> Result<(), Box<dyn std::error::Error>> {
    let (source, destination, key_path, store_key_path) = match args {
        [source, destination, key] => (source, destination, key, None),
        [source, destination, key, flag, store_key] if flag == "--store-key-file" =>
            (source, destination, key, Some(store_key)),
        _ => return Err(io::Error::other("usage: emda-server encrypted-backup|encrypted-restore|encrypted-checkpoint <source> <destination> <key-file> [--store-key-file <file>]").into()),
    };
    let key = load_key(Path::new(key_path))?;
    if command == "encrypted-restore" {
        if let Some(path) = store_key_path {
            let store_key = load_key(Path::new(path))?;
            Store::restore_native_encrypted_detailed(
                source,
                destination,
                &key,
                &store_key,
                FullLogRestoreLimits::default(),
            )?;
        } else {
            Store::restore_encrypted_detailed(
                source,
                destination,
                &key,
                FullLogRestoreLimits::default(),
            )?;
        }
    } else {
        if !Path::new(source).join("records.log").is_file() {
            return Err(io::Error::other("backup source is missing its store log").into());
        }
        let store = match store_key_path {
            Some(path) => {
                let store_key = load_key(Path::new(path))?;
                Store::open_encrypted_with_limits(source, &store_key, Default::default())?
            }
            None => Store::open(source)?,
        };
        if command == "encrypted-checkpoint" {
            let digest = store.checkpoint_encrypted_detailed(destination, &key)?;
            println!("{}", crate::protocol::hex(&digest));
        } else {
            store.backup_encrypted_detailed(destination, &key, FullLogBackupLimits::default())?;
        }
    }
    Ok(())
}

pub(crate) fn load_key(path: &Path) -> io::Result<Zeroizing<[u8; 32]>> {
    let file = File::from(rustix::fs::open(
        path,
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
            "encryption key must be a private operator-owned regular file with exactly 32 bytes",
        ));
    }
    let mut key_file = file;
    let mut key = Zeroizing::new([0; 32]);
    key_file.read_exact(&mut key[..])?;
    if key_file.read(&mut [0])? != 0 {
        return Err(io::Error::other("encryption key changed length"));
    }
    Ok(key)
}
