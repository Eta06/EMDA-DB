use database_engine::{
    FullLogBackupLimits, FullLogRestoreLimits, Store, apply_encrypted_log_segment_with_report,
    backup_encrypted_project, restore_encrypted_project, restore_encrypted_project_at,
    restore_encrypted_project_replica_at,
};
use rustix::fs::{Mode, OFlags};
use std::ffi::{OsStr, OsString};
use std::fs::File;
use std::io::{self, Read};
use std::os::unix::fs::MetadataExt;
use std::path::Path;
use zeroize::Zeroizing;

pub fn segment(args: &[OsString], apply: bool) -> Result<(), Box<dyn std::error::Error>> {
    let [first, second, third, fourth, file_cap, scan_cap] = args else {
        return Err(io::Error::other(
            "usage: emda-server encrypted-segment-export <store> <segment> <archive-key> <start> <file-cap> <scan-cap>; encrypted-segment-apply <base-archive> <segment> <new-archive> <archive-key> <file-cap> <scan-cap>",
        ).into());
    };
    let limits = FullLogBackupLimits {
        max_file_bytes: Some(parse_bytes(file_cap)?),
        max_log_scan_bytes: Some(parse_bytes(scan_cap)?),
    };
    if apply {
        let key = load_key(Path::new(fourth))?;
        let end = apply_encrypted_log_segment_with_report(first, second, third, &key, limits)?;
        println!("{}", serde_json::json!({ "verified_log_bytes": end }));
    } else {
        let source = Path::new(first);
        if !source.join("records.log").is_file() {
            return Err(io::Error::other("segment source is missing its store log").into());
        }
        let key = load_key(Path::new(third))?;
        let store = Store::open_with_limits(source, limits.max_log_scan_bytes, None)?;
        store.export_encrypted_log_segment(parse_bytes(fourth)?, second, &key, limits)?;
    }
    Ok(())
}

pub fn project_archive(args: &[OsString], restore: bool) -> Result<(), Box<dyn std::error::Error>> {
    let [
        source,
        destination,
        archive_key,
        max_bytes,
        max_scan,
        rest @ ..,
    ] = args
    else {
        return Err(io::Error::other(
            "usage: emda-server encrypted-project-backup|encrypted-project-restore <source> <destination> <archive-key> <max-bytes-per-store> <max-scan-per-store> [--store-key-file <file>]",
        ).into());
    };
    let archive_key = load_key(Path::new(archive_key))?;
    let maximum = Some(parse_bytes(max_bytes)?);
    let scan = Some(parse_bytes(max_scan)?);
    let store_key = match rest {
        [flag, key] if flag == "--store-key-file" => Some(load_key(Path::new(key))?),
        [] if !restore => None,
        _ => return Err(io::Error::other("expected --store-key-file and a key path").into()),
    };
    if let (true, Some(store_key)) = (restore, store_key.as_deref()) {
        restore_encrypted_project(
            source,
            destination,
            &archive_key,
            store_key,
            FullLogRestoreLimits {
                max_log_bytes: maximum,
                max_log_scan_bytes: scan,
            },
        )?;
    } else {
        backup_encrypted_project(
            source,
            destination,
            &archive_key,
            store_key.as_deref(),
            FullLogBackupLimits {
                max_file_bytes: maximum,
                max_log_scan_bytes: scan,
            },
        )?;
    }
    Ok(())
}

pub fn verify(args: &[OsString]) -> Result<(), Box<dyn std::error::Error>> {
    let [source, key, max_log_bytes] = args else {
        return Err(io::Error::other(
            "usage: emda-server encrypted-verify <archive> <key-file> <max-log-bytes>",
        )
        .into());
    };
    let key = load_key(Path::new(key))?;
    let log_bytes = Store::verify_encrypted_backup(source, &key, parse_bytes(max_log_bytes)?)?;
    println!("{}", serde_json::json!({ "verified_log_bytes": log_bytes }));
    Ok(())
}

pub fn project_restore_at(
    args: &[OsString],
    replicas: bool,
) -> Result<(), Box<dyn std::error::Error>> {
    let (source, sql, rest) = match args {
        [data, sql, rest @ ..] if replicas => (data, Some(sql), rest),
        [source, rest @ ..] if !replicas => (source, None, rest),
        _ => {
            return Err(io::Error::other(
                "expected a project archive or separate data and SQL archives",
            )
            .into());
        }
    };
    let [
        checkpoint,
        destination,
        archive_key,
        store_key,
        max_bytes,
        max_scan,
    ] = rest
    else {
        return Err(io::Error::other(
            "after the source paths, supply <checkpoint-directory> <destination> <archive-key> <store-key> <max-bytes-per-store> <max-scan-per-store>",
        ).into());
    };
    let archive_key = load_key(Path::new(archive_key))?;
    let store_key = load_key(Path::new(store_key))?;
    let limits = FullLogRestoreLimits {
        max_log_bytes: Some(parse_bytes(max_bytes)?),
        max_log_scan_bytes: Some(parse_bytes(max_scan)?),
    };
    if let Some(sql) = sql {
        restore_encrypted_project_replica_at(
            [Path::new(source), Path::new(sql)],
            checkpoint,
            destination,
            &archive_key,
            &store_key,
            limits,
        )?;
    } else {
        restore_encrypted_project_at(
            source,
            checkpoint,
            destination,
            &archive_key,
            &store_key,
            limits,
        )?;
    }
    Ok(())
}

pub fn project_checkpoint_info(args: &[OsString]) -> Result<(), Box<dyn std::error::Error>> {
    let [checkpoint, archive_key] = args else {
        return Err(io::Error::other(
            "usage: emda-server encrypted-project-checkpoint-info <checkpoint-directory> <archive-key>",
        ).into());
    };
    let key = load_key(Path::new(archive_key))?;
    let [data, sql] = database_engine::encrypted_project_checkpoint_offsets(checkpoint, &key)?;
    println!(
        "{}",
        serde_json::json!({ "data_log_bytes": data, "sql_log_bytes": sql })
    );
    Ok(())
}

pub fn project_checkpoint_verify(args: &[OsString]) -> Result<(), Box<dyn std::error::Error>> {
    let [checkpoint, archive_key, scan] = args else {
        return Err("expected <checkpoint-directory> <archive-key> <max-scan-bytes>".into());
    };
    let key = load_key(Path::new(archive_key))?;
    database_engine::verify_encrypted_project_replica_checkpoint(
        checkpoint,
        &key,
        parse_bytes(scan)?,
    )?;
    Ok(())
}

pub fn restore_at(args: &[OsString]) -> Result<(), Box<dyn std::error::Error>> {
    let [
        source,
        destination,
        archive_key,
        store_key,
        log_end,
        max_scan_bytes,
    ] = args
    else {
        return Err(io::Error::other(
            "usage: emda-server encrypted-restore-at <archive> <destination> <archive-key> <store-key> <log-end-bytes> <max-scan-bytes>",
        ).into());
    };
    let archive_key = load_key(Path::new(archive_key))?;
    let store_key = load_key(Path::new(store_key))?;
    let log_end = parse_bytes(log_end)?;
    Store::restore_native_encrypted_at(
        source,
        destination,
        &archive_key,
        &store_key,
        log_end,
        FullLogRestoreLimits {
            max_log_bytes: Some(log_end),
            max_log_scan_bytes: Some(parse_bytes(max_scan_bytes)?),
        },
    )?;
    Ok(())
}

pub fn run(args: &[OsString], command: &OsStr) -> Result<(), Box<dyn std::error::Error>> {
    let [source, destination, key_path, options @ ..] = args else {
        return Err(io::Error::other("usage: emda-server encrypted-backup|encrypted-restore|encrypted-checkpoint <source> <destination> <key-file> [--store-key-file <file>] [--new-witness v2] [--max-file-bytes <bytes> | --max-log-bytes <bytes>] [--max-log-scan-bytes <bytes>]").into());
    };
    let mut store_key_path = None;
    let mut backup_limits = FullLogBackupLimits::default();
    let mut fresh_v2 = false;
    let mut restore_limits = FullLogRestoreLimits::default();
    let mut pairs = options.chunks_exact(2);
    for pair in &mut pairs {
        let [option, value] = pair else {
            unreachable!()
        };
        match option.to_str() {
            Some("--store-key-file") if store_key_path.is_none() => store_key_path = Some(value),
            Some("--max-file-bytes")
                if command == "encrypted-backup" && backup_limits.max_file_bytes.is_none() =>
            {
                backup_limits.max_file_bytes = Some(parse_bytes(value)?);
            }
            Some("--new-witness")
                if command == "encrypted-restore" && !fresh_v2 && value == "v2" =>
            {
                fresh_v2 = true
            }
            Some("--max-log-bytes")
                if command == "encrypted-restore" && restore_limits.max_log_bytes.is_none() =>
            {
                restore_limits.max_log_bytes = Some(parse_bytes(value)?);
            }
            Some("--max-log-scan-bytes")
                if command == "encrypted-backup" && backup_limits.max_log_scan_bytes.is_none() =>
            {
                backup_limits.max_log_scan_bytes = Some(parse_bytes(value)?);
            }
            Some("--max-log-scan-bytes")
                if command == "encrypted-restore"
                    && restore_limits.max_log_scan_bytes.is_none() =>
            {
                restore_limits.max_log_scan_bytes = Some(parse_bytes(value)?);
            }
            _ => {
                return Err(
                    io::Error::other("unknown, repeated or inapplicable backup option").into(),
                );
            }
        }
    }
    if !pairs.remainder().is_empty() {
        return Err(io::Error::other("missing backup option value").into());
    }
    let key = load_key(Path::new(key_path))?;
    if command == "encrypted-restore" {
        if fresh_v2 && store_key_path.is_some() {
            return Err(
                io::Error::other("--new-witness v2 requires a plaintext destination").into(),
            );
        }
        if fresh_v2 {
            Store::restore_encrypted_as_v2_detailed(source, destination, &key, restore_limits)?;
        } else if let Some(path) = store_key_path {
            let store_key = load_key(Path::new(path))?;
            Store::restore_native_encrypted_detailed(
                source,
                destination,
                &key,
                &store_key,
                restore_limits,
            )?;
        } else {
            Store::restore_encrypted_detailed(source, destination, &key, restore_limits)?;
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
            store.backup_encrypted_detailed(destination, &key, backup_limits)?;
        }
    }
    Ok(())
}

fn parse_bytes(value: &OsStr) -> io::Result<u64> {
    value
        .to_str()
        .filter(|text| text.bytes().all(|b| b.is_ascii_digit()))
        .and_then(|text| text.parse().ok())
        .ok_or_else(|| io::Error::other("byte limit must be an unsigned decimal integer"))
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
