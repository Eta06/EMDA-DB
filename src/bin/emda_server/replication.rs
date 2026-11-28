//! Private single-project export endpoint. Filesystem access controls the
//! operator boundary; remote operators reach it over an SSH channel.

use crate::{Backend, Server, encrypted_backup, remaining};
use database_engine::FullLogBackupLimits;
use rustix::event::{PollFd, PollFlags, Timespec, poll};
use rustix::fs::{Mode, OFlags};
use serde::Deserialize;
use std::ffi::OsString;
use std::fs::{self, DirBuilder, File, FileType};
use std::io::{self, Read, Write};
use std::os::unix::fs::{DirBuilderExt, FileTypeExt, MetadataExt, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::Arc;
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

const MAGIC_V1: &[u8; 8] = b"EMDAREP1";
const MAGIC: &[u8; 8] = b"EMDAREP2";
const MAX_FILE: u64 = 64 * 1024 * 1024;
const IDLE: u8 = 0;
const SEGMENT: u8 = 1;
const ERROR: u8 = 2;
const FREEZE: u8 = 3;
const FREEZE_RECEIPT_CAP: u64 = 2048;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    directory: PathBuf,
    archive_key: PathBuf,
    max_file_bytes: u64,
    max_scan_bytes: u64,
    timeout_ms: u64,
    #[serde(default)]
    allow_kv_freeze: bool,
}

pub struct Listener {
    signal: Option<UnixStream>,
    task: Option<JoinHandle<()>>,
}

struct TransferSocket {
    stream: UnixStream,
    deadline: Instant,
}

impl TransferSocket {
    fn new(stream: UnixStream, timeout: Duration) -> io::Result<Self> {
        stream.set_nonblocking(true)?;
        Ok(Self {
            stream,
            deadline: Instant::now() + timeout,
        })
    }

    fn transfer<T>(
        &mut self,
        interest: PollFlags,
        mut operation: impl FnMut(&mut UnixStream) -> io::Result<T>,
    ) -> io::Result<T> {
        loop {
            let left = remaining(self.deadline)?;
            match operation(&mut self.stream) {
                Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => {}
                result => return result,
            }
            let timeout = Timespec {
                tv_sec: left.as_secs() as _,
                tv_nsec: left.subsec_nanos().into(),
            };
            let mut fds = [PollFd::new(&self.stream, interest)];
            match poll(&mut fds, Some(&timeout)) {
                Ok(_) | Err(rustix::io::Errno::INTR) => {}
                Err(error) => return Err(error.into()),
            }
        }
    }
}

impl Read for TransferSocket {
    fn read(&mut self, bytes: &mut [u8]) -> io::Result<usize> {
        self.transfer(PollFlags::IN, |stream| stream.read(bytes))
    }
}

impl Write for TransferSocket {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        self.transfer(PollFlags::OUT, |stream| stream.write(bytes))
    }

    fn flush(&mut self) -> io::Result<()> {
        self.stream.flush()
    }
}

impl Drop for Listener {
    fn drop(&mut self) {
        drop(self.signal.take());
        if let Some(task) = self.task.take() {
            let _ = task.join();
        }
    }
}

impl Listener {
    pub fn start(server: Arc<Server>, config: Config) -> Result<Self, Box<dyn std::error::Error>> {
        let Backend::Local(hosted) = &server.backend else {
            return Err("replication requires a local project".into());
        };
        if hosted.projects.len() != 1
            || !config.directory.is_absolute()
            || !(128..=MAX_FILE).contains(&config.max_file_bytes)
            || !(1..=1 << 30).contains(&config.max_scan_bytes)
            || !(100..=60_000).contains(&config.timeout_ms)
            || (config.allow_kv_freeze
                && (config.max_file_bytes < FREEZE_RECEIPT_CAP
                    || !hosted
                        .projects
                        .values()
                        .any(|project| project.is_kv_shard())))
        {
            return Err("invalid private replication configuration".into());
        }
        ensure_private(&config.directory, FileType::is_dir)?;
        let lock_path = config.directory.join("endpoint.lock");
        let lock = File::from(rustix::fs::open(
            &lock_path,
            OFlags::CREATE | OFlags::RDWR | OFlags::NONBLOCK | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::RUSR | Mode::WUSR,
        )?);
        let lock_info = lock.metadata()?;
        if !lock_info.is_file() || lock_info.nlink() != 1 || !private(&lock_info) {
            return Err("invalid replication endpoint lock".into());
        }
        fs2::FileExt::try_lock_exclusive(&lock)?;
        let key = encrypted_backup::load_key(&config.archive_key)?;
        let work = config.directory.join("replication-work");
        match DirBuilder::new().mode(0o700).create(&work) {
            Ok(()) => File::open(&config.directory)?.sync_all()?,
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {}
            Err(error) => return Err(error.into()),
        }
        ensure_private(&work, FileType::is_dir)?;
        let artifact = work.join("segment.emda");
        remove_expected(&artifact, FileType::is_file)?;
        database_engine::cleanup_abandoned_staging(&work)?;
        let socket_path = config.directory.join("export.sock");
        remove_expected(&socket_path, FileType::is_socket)?;
        let (signal, shutdown) = UnixStream::pair()?;
        let listener = UnixListener::bind(&socket_path)?;
        listener.set_nonblocking(true)?;
        fs::set_permissions(&socket_path, fs::Permissions::from_mode(0o600))?;
        let task = thread::Builder::new()
            .name("emda-replication".into())
            .spawn(move || {
                let _lock = lock;
                let Backend::Local(hosted) = &server.backend else {
                    return;
                };
                let project = hosted
                    .projects
                    .values()
                    .next()
                    .expect("one replication project");
                let mut fds = [
                    PollFd::new(&shutdown, PollFlags::IN),
                    PollFd::new(&listener, PollFlags::IN),
                ];
                loop {
                    match poll(&mut fds, None) {
                        Err(rustix::io::Errno::INTR) => continue,
                        Err(_) => break,
                        Ok(_) if !fds[0].revents().is_empty() => break,
                        Ok(_) => {}
                    }
                    if let Ok((stream, _)) = listener.accept() {
                        if let Ok(mut socket) =
                            TransferSocket::new(stream, Duration::from_millis(config.timeout_ms))
                        {
                            let _ = serve(&mut socket, project, &artifact, &key, &config);
                        }
                    }
                }
                let _ = remove_expected(&socket_path, FileType::is_socket);
            })?;
        Ok(Self {
            signal: Some(signal),
            task: Some(task),
        })
    }
}

fn private(info: &fs::Metadata) -> bool {
    info.uid() == rustix::process::geteuid().as_raw() && info.mode() & 0o077 == 0
}

fn ensure_private(path: &Path, kind: fn(&FileType) -> bool) -> io::Result<()> {
    let info = path.symlink_metadata()?;
    if !kind(&info.file_type()) || !private(&info) {
        return Err(io::Error::other("expected private replication path"));
    }
    Ok(())
}

fn remove_expected(path: &Path, kind: fn(&FileType) -> bool) -> io::Result<()> {
    match ensure_private(path, kind) {
        Ok(()) => fs::remove_file(path),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error),
    }
}

fn serve(
    client: &mut TransferSocket,
    project: &crate::project::Project,
    artifact: &Path,
    key: &[u8; 32],
    config: &Config,
) -> io::Result<()> {
    let mut request = [0; 17];
    client.read_exact(&mut request)?;
    let version = &request[..8];
    let kind = request[8];
    if (version != MAGIC && version != MAGIC_V1)
        || kind > FREEZE
        || (kind >= 2 && version == MAGIC_V1)
    {
        return client.write_all(&[ERROR]);
    }
    let mut cap = config.max_file_bytes;
    if version == MAGIC {
        let mut bytes = [0; 8];
        client.read_exact(&mut bytes)?;
        let requested = u64::from_be_bytes(bytes);
        if !(128..=MAX_FILE).contains(&requested) {
            return client.write_all(&[ERROR]);
        }
        cap = cap.min(requested);
    }
    let start = u64::from_be_bytes(request[9..].try_into().expect("fixed-size cursor"));
    if kind == FREEZE {
        if !config.allow_kv_freeze || start != 0 || cap < FREEZE_RECEIPT_CAP {
            return client.write_all(&[ERROR]);
        }
        let mut transition = [0; 32];
        client.read_exact(&mut transition)?;
        return match project.freeze_kv_writes(
            transition,
            key,
            config.max_scan_bytes,
            client.deadline,
        ) {
            Ok(receipt) => {
                let bytes = serde_json::to_vec(&receipt)?;
                response_header(client, bytes.len() as u64)?;
                client.write_all(&bytes)
            }
            Err(_) => client.write_all(&[ERROR]),
        };
    }
    if kind == 2 {
        if start != 0 {
            return client.write_all(&[ERROR]);
        }
        return match project.replication_checkpoint(key, config.max_scan_bytes) {
            Ok(Some(manifest)) => {
                response_header(client, manifest.len() as u64)?;
                client.write_all(&manifest)
            }
            Ok(None) => client.write_all(&[IDLE]),
            Err(_) => client.write_all(&[ERROR]),
        };
    }
    remove_expected(artifact, FileType::is_file)?;
    let result = project.export_replication(
        request[8] == 1,
        start,
        artifact,
        key,
        FullLogBackupLimits {
            max_file_bytes: Some(cap),
            max_log_scan_bytes: Some(config.max_scan_bytes),
        },
    );
    match result {
        Ok(None) => client.write_all(&[IDLE]),
        Err(_) => client.write_all(&[ERROR]),
        Ok(Some(())) => {
            let mut file = File::open(artifact)?;
            let size = file.metadata()?.len();
            // The descriptor pins the bytes after the spool name is removed.
            fs::remove_file(artifact)?;
            response_header(client, size)?;
            io::copy(&mut file, client)?;
            Ok(())
        }
    }
}

fn response_header(client: &mut TransferSocket, size: u64) -> io::Result<()> {
    client.write_all(&[SEGMENT])?;
    client.write_all(&size.to_be_bytes())
}

pub fn fetch(args: &[OsString]) -> Result<ExitCode, Box<dyn std::error::Error>> {
    let [path, store, start, cap] = args else {
        return Err(
            "usage: emda-server replication-fetch <socket> <data|sql|checkpoint> <start> <file-cap>".into(),
        );
    };
    let store = match store.to_str() {
        Some("data") => 0,
        Some("sql") => 1,
        Some("checkpoint") => 2,
        _ => return Err("invalid replication store".into()),
    };
    let start: u64 = start.to_str().ok_or("invalid cursor")?.parse()?;
    let cap: u64 = cap.to_str().ok_or("invalid file cap")?.parse()?;
    if !(128..=MAX_FILE).contains(&cap) {
        return Err("invalid replication file cap".into());
    }
    fetch_request(Path::new(path), store, start, cap, &[])
}

pub fn freeze(args: &[OsString]) -> Result<ExitCode, Box<dyn std::error::Error>> {
    let [path, transition] = args else {
        return Err("usage: emda-server replication-freeze <socket> <transition-id-hex>".into());
    };
    let transition = transition
        .to_str()
        .filter(|hex| hex.len() == 64)
        .and_then(crate::protocol::from_hex)
        .filter(|id| id.as_slice() != [0; 32])
        .ok_or("expected a nonzero 32-byte hexadecimal transition ID")?;
    fetch_request(Path::new(path), FREEZE, 0, FREEZE_RECEIPT_CAP, &transition)
}

fn fetch_request(
    path: &Path,
    store: u8,
    start: u64,
    cap: u64,
    extra: &[u8],
) -> Result<ExitCode, Box<dyn std::error::Error>> {
    let socket = UnixStream::connect(path)?;
    let mut stream = TransferSocket::new(socket, Duration::from_secs(65))?;
    stream.write_all(MAGIC)?;
    stream.write_all(&[store])?;
    stream.write_all(&start.to_be_bytes())?;
    stream.write_all(&cap.to_be_bytes())?;
    stream.write_all(extra)?;
    let mut status = [0];
    stream.read_exact(&mut status)?;
    match status[0] {
        IDLE => Ok(ExitCode::from(3)),
        SEGMENT => {
            let mut size = [0; 8];
            stream.read_exact(&mut size)?;
            let size = u64::from_be_bytes(size);
            if size == 0 || size > cap {
                return Err("replication segment exceeds file cap".into());
            }
            let mut out = io::stdout().lock();
            let mut left = size;
            let mut buffer = [0; 64 * 1024];
            while left != 0 {
                let count = left.min(buffer.len() as u64) as usize;
                stream.read_exact(&mut buffer[..count]).map_err(|error| {
                    io::Error::new(
                        error.kind(),
                        format!("receive replication segment: {error}"),
                    )
                })?;
                out.write_all(&buffer[..count]).map_err(|error| {
                    io::Error::new(
                        error.kind(),
                        format!("write replication segment to stdout: {error}"),
                    )
                })?;
                left -= count as u64;
            }
            out.flush()?;
            Ok(ExitCode::SUCCESS)
        }
        _ => Err("replication source did not provide a segment".into()),
    }
}

pub fn fetch_failure_code(error: &(dyn std::error::Error + 'static)) -> ExitCode {
    match error.downcast_ref::<io::Error>().map(io::Error::kind) {
        Some(
            io::ErrorKind::NotFound
            | io::ErrorKind::ConnectionRefused
            | io::ErrorKind::ConnectionReset
            | io::ErrorKind::ConnectionAborted
            | io::ErrorKind::BrokenPipe
            | io::ErrorKind::UnexpectedEof
            | io::ErrorKind::TimedOut,
        ) => ExitCode::from(75),
        _ => ExitCode::FAILURE,
    }
}
