//! TLS front end for the standalone EMDA-DB service.

mod connections;
mod encrypted_backup;
mod harbor_ingress;
mod kv_freeze;
mod maintenance;
mod project;
mod protocol;
mod replication;
mod reshard;
#[path = "../../remote/server_crl.rs"]
mod server_crl;
#[path = "../../remote/trust_window.rs"]
mod trust_window;

use connections::{Connection, Handlers};
use database_engine::remote::{MAX_SESSION_REQUESTS, SESSION_ALPN};
use project::{Admission, Config, HostedProjects};
use protocol::Failure;
use rustix::event::{PollFd, PollFlags, poll};
use rustls::crypto::aws_lc_rs;
use rustls::pki_types::{
    CertificateDer, CertificateRevocationListDer, PrivateKeyDer, pem::PemObject,
};
use rustls::{ServerConfig, ServerConnection, StreamOwned};
use signal_hook::consts::{SIGHUP, SIGINT, SIGTERM};
use std::fs::File;
use std::io::{self, IoSlice, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::os::fd::AsFd;
use std::os::unix::fs::MetadataExt;
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::Arc;
use std::time::{Duration, Instant};

struct Server {
    tls: ListenerTls,
    backend: Backend,
    connections: Arc<Admission>,
    handlers: Handlers,
    timeout: Duration,
}

#[cfg(feature = "packed-sql")]
struct PackedMaintenance {
    stop: Arc<std::sync::atomic::AtomicBool>,
    thread: Option<std::thread::JoinHandle<()>>,
}

#[cfg(feature = "packed-sql")]
impl Drop for PackedMaintenance {
    fn drop(&mut self) {
        self.stop.store(true, std::sync::atomic::Ordering::Release);
        if let Some(thread) = self.thread.take() {
            thread.thread().unpark();
            let _ = thread.join();
        }
    }
}

// The downstream TLS flush is part of an admitted Harbor request, even
// when forwarding failed. Consume the reply before the next session read.
struct Reply {
    header: Option<[u8; 4]>,
    frame: Vec<u8>,
    _permit: Option<project::Permit>,
}

impl Reply {
    fn local(frame: Vec<u8>) -> Self {
        Self {
            header: None,
            frame,
            _permit: None,
        }
    }

    fn forwarded(result: Result<Vec<u8>, Failure>, permit: project::Permit) -> io::Result<Self> {
        let (header, frame) = match result {
            Ok(body) => (Some((body.len() as u32).to_be_bytes()), body),
            Err(error) => (None, protocol::response_frame(Err(error))?),
        };
        Ok(Self {
            header,
            frame,
            _permit: Some(permit),
        })
    }

    fn send(self, write: impl FnOnce(&[&[u8]]) -> io::Result<()>) -> io::Result<()> {
        let prefix: &[u8] = self.header.as_ref().map_or(&[], |bytes| bytes.as_slice());
        write(&[prefix, &self.frame])
    }
}

#[test]
fn harbor_reply_holds_only_its_project_slot_until_send_returns() {
    let project = Arc::new(Admission::new(1));
    let neighbor = Arc::new(Admission::new(1));
    for fail_forward in [false, true] {
        for fail_write in [false, true] {
            let result = if fail_forward {
                Err(Failure::Unavailable)
            } else {
                Ok(b"{}".to_vec())
            };
            let reply = Reply::forwarded(result, project.enter().unwrap()).unwrap();
            let sent = reply.send(|parts| {
                assert!(project.enter().is_none());
                assert!(neighbor.enter().is_some());
                let bytes = parts.concat();
                let length = u32::from_be_bytes(bytes[..4].try_into().unwrap()) as usize;
                assert_eq!(length, bytes.len() - 4);
                if fail_forward {
                    assert!(
                        std::str::from_utf8(&bytes[4..])
                            .unwrap()
                            .contains("unavailable")
                    );
                } else {
                    assert_eq!(&bytes[4..], b"{}");
                }
                if fail_write {
                    return Err(io::ErrorKind::BrokenPipe.into());
                }
                Ok(())
            });
            assert_eq!(sent.is_err(), fail_write);
            assert!(project.is_idle());
        }
    }
}

enum Backend {
    Local(HostedProjects),
    Harbor(harbor_ingress::Ingress),
}

fn tls_provider(require_hybrid: bool) -> rustls::crypto::CryptoProvider {
    let mut provider = aws_lc_rs::default_provider();
    if require_hybrid {
        provider.kx_groups = vec![aws_lc_rs::kx_group::X25519MLKEM768];
        provider.cipher_suites = vec![aws_lc_rs::cipher_suite::TLS13_AES_256_GCM_SHA384];
    }
    provider
}

struct ClientTrust {
    ca: PathBuf,
    crl: Option<PathBuf>,
    issuer_crl: Option<PathBuf>,
}

fn load_server_tls(
    certificate: &Path,
    key: &Path,
    require_hybrid: bool,
    client_auth: Option<&ClientTrust>,
) -> Result<ServerConfig, Box<dyn std::error::Error>> {
    // Reload runs on the listener thread. Refuse FIFOs without blocking.
    let certificates = CertificateDer::pem_reader_iter(open_config_file(certificate)?)
        .collect::<Result<Vec<_>, _>>()?;
    let key = PrivateKeyDer::from_pem_reader(open_config_file(key)?)?;
    let provider = Arc::new(tls_provider(require_hybrid));
    let builder = ServerConfig::builder_with_provider(Arc::clone(&provider))
        .with_protocol_versions(&[&rustls::version::TLS13])?;
    let mut trust_window = None;
    let builder = if let Some(trust) = client_auth {
        let (roots, window) = trust_window::TrustWindow::load(CertificateDer::pem_reader_iter(
            open_config_file(&trust.ca)?,
        ))?;
        trust_window = Some(window);
        let mut verifier =
            rustls::server::WebPkiClientVerifier::builder_with_provider(Arc::new(roots), provider);
        if let Some(crl) = &trust.crl {
            // Keep full-chain checks and unknown status fatal even with one list.
            let leaf = read_config_bytes(open_config_file(crl)?)?;
            if let Some(path) = &trust.issuer_crl {
                let issuer = read_config_bytes(open_config_file(path)?)?;
                server_crl::validate_pair(&leaf, &issuer)
                    .map_err(|_| "invalid management client CRL pair")?;
                verifier = verifier.with_crls([leaf.into(), issuer.into()]);
            } else {
                verifier = verifier.with_crls([CertificateRevocationListDer::from(leaf)]);
            }
            verifier = verifier.enforce_revocation_expiration();
        } else if trust.issuer_crl.is_some() {
            return Err("client_issuer_crl requires client_crl".into());
        }
        builder.with_client_cert_verifier(verifier.build()?)
    } else {
        builder.with_no_client_auth()
    };
    let mut tls = builder.with_single_cert(certificates, key)?;
    if let Some(window) = trust_window {
        tls.time_provider = Arc::new(window);
    }
    tls.session_storage = Arc::new(rustls::server::NoServerSessionStorage {});
    tls.send_tls13_tickets = 0;
    Ok(tls)
}

struct ListenerTls {
    cert: PathBuf,
    key: PathBuf,
    require_hybrid: bool,
    current: parking_lot::RwLock<Arc<ServerConfig>>,
}

impl ListenerTls {
    fn new(
        cert: &Path,
        key: &Path,
        require_hybrid: bool,
    ) -> Result<Self, Box<dyn std::error::Error>> {
        Ok(Self {
            cert: cert.to_owned(),
            key: key.to_owned(),
            require_hybrid,
            current: parking_lot::RwLock::new(Self::load(cert, key, require_hybrid)?),
        })
    }

    fn load(
        cert: &Path,
        key: &Path,
        require_hybrid: bool,
    ) -> Result<Arc<ServerConfig>, Box<dyn std::error::Error>> {
        let mut tls = load_server_tls(cert, key, require_hybrid, None)?;
        tls.alpn_protocols.push(SESSION_ALPN.to_vec());
        Ok(Arc::new(tls))
    }

    fn reload(&self) -> Result<(), Box<dyn std::error::Error>> {
        let next = Self::load(&self.cert, &self.key, self.require_hybrid)?;
        *self.current.write() = next;
        Ok(())
    }
}

impl Server {
    fn open(config: &Config, single_project: bool) -> Result<Self, Box<dyn std::error::Error>> {
        Ok(Self {
            tls: ListenerTls::new(&config.tls_cert, &config.tls_key, config.require_hybrid_kex)?,
            backend: Backend::Local(config.open_projects(single_project)?),
            connections: Arc::new(Admission::new(config.max_connections)),
            handlers: Handlers::default(),
            timeout: Duration::from_millis(config.timeout_ms),
        })
    }

    fn start_idle_reaper(self: &Arc<Self>) -> io::Result<Option<project::IdleTask>> {
        let Backend::Local(hosted) = &self.backend else {
            return Ok(None);
        };
        let Some(reaper) = &hosted.idle_reaper else {
            return Ok(None);
        };
        let server = Arc::clone(self);
        reaper
            .start(move || {
                let Backend::Local(hosted) = &server.backend else {
                    unreachable!("only local projects have an idle reaper");
                };
                let now = Instant::now();
                hosted
                    .projects
                    .values()
                    .filter_map(|p| p.reap_idle(now))
                    .min()
            })
            .map(Some)
    }

    #[cfg(feature = "packed-sql")]
    fn start_packed_maintenance(self: &Arc<Self>) -> io::Result<Option<PackedMaintenance>> {
        use std::sync::atomic::{AtomicBool, Ordering};

        const RETRY_INTERVAL: Duration = Duration::from_millis(5);
        const POLL_INTERVAL: Duration = Duration::from_millis(250);

        let Backend::Local(hosted) = &self.backend else {
            return Ok(None);
        };
        if !hosted
            .projects
            .values()
            .any(project::Project::has_packed_maintenance)
        {
            return Ok(None);
        }
        let server = Arc::downgrade(self);
        let stop = Arc::new(AtomicBool::new(false));
        let stopping = Arc::clone(&stop);
        let thread = std::thread::Builder::new()
            .name("emda-packed".into())
            .spawn(move || {
                let mut retry_delay = RETRY_INTERVAL;
                while !stopping.load(Ordering::Acquire) {
                    let Some(server) = server.upgrade() else {
                        break;
                    };
                    let Backend::Local(hosted) = &server.backend else {
                        break;
                    };
                    let mut retry = false;
                    for project in hosted.projects.values() {
                        if stopping.load(Ordering::Acquire) {
                            break;
                        }
                        retry |= project.maintain_packed_sql();
                    }
                    drop(server);
                    if retry {
                        std::thread::park_timeout(retry_delay);
                        retry_delay = (retry_delay * 2).min(POLL_INTERVAL);
                    } else {
                        std::thread::park_timeout(POLL_INTERVAL);
                        retry_delay = RETRY_INTERVAL;
                    }
                }
            })?;
        for project in hosted.projects.values() {
            project.register_packed_worker(thread.thread());
        }
        Ok(Some(PackedMaintenance {
            stop,
            thread: Some(thread),
        }))
    }

    fn accept(self: &Arc<Self>, socket: TcpStream) -> io::Result<()> {
        let Some(permit) = self.connections.enter() else {
            return Ok(());
        };
        let Some(connection) = self.handlers.dispatch(Connection {
            socket,
            deadline: Instant::now() + self.timeout,
            permit,
        }) else {
            return Ok(());
        };
        let server = Arc::clone(self);
        // The connection owns the slot even if thread creation fails.
        std::thread::Builder::new()
            .name("emda-client".into())
            .spawn(move || {
                let mut connection = connection;
                loop {
                    let _ = server.handle(connection.socket, connection.deadline);
                    let Some(next) = server.handlers.next(connection.permit) else {
                        break;
                    };
                    connection = next;
                }
            })?;
        Ok(())
    }

    fn handle(&self, socket: TcpStream, deadline: Instant) -> io::Result<()> {
        socket.set_nonblocking(true)?;
        socket.set_nodelay(true)?;
        let mut connection = ServerConnection::new(Arc::clone(&self.tls.current.read()))
            .map_err(io::Error::other)?;
        connection.set_buffer_limit(Some(protocol::MAX_FRAME));
        let mut stream = StreamOwned::new(connection, DeadlineSocket { socket, deadline });
        let mut deadline = deadline;
        let mut first = [0];
        for index in 1..=MAX_SESSION_REQUESTS {
            let prefix = if index == 1 { &first[..0] } else { &first[..] };
            stream.sock.deadline = match &self.backend {
                Backend::Local(_) => deadline,
                Backend::Harbor(_) => deadline.min(Instant::now() + Duration::from_secs(5)),
            };
            let mut input = prefix.chain(&mut stream);
            let frame = protocol::read_frame(&mut input)?;
            // A rejected length leaves the stream unaligned. An excessive
            // parameter count is a Limit on an already consumed frame.
            let mut close = index == MAX_SESSION_REQUESTS || frame.is_err();
            let reply = match &self.backend {
                Backend::Local(hosted) => {
                    let request = frame.and_then(|body| protocol::parse_request(&body));
                    if index > 1 && self.handlers.is_stopping() {
                        return send_tls_reply(&mut stream, &[], true);
                    }
                    close |= match &request {
                        Ok(request) => request.version != protocol::VERSION,
                        Err(error) => !matches!(error, Failure::Limit),
                    };
                    Reply::local(protocol::project_frame(request.and_then(|request| {
                        if request.version != protocol::VERSION {
                            return Err(Failure::UnsupportedVersion);
                        }
                        let project = hosted
                            .projects
                            .get(&request.project)
                            .ok_or(Failure::Unauthorized)?;
                        project.execute_reply(request, deadline)
                    }))?)
                }
                Backend::Harbor(ingress) => {
                    // Authenticate and resolve each frame independently. Never hold a
                    // route permit or a worker connection across the idle interval.
                    let admitted = frame.and_then(|body| ingress.admit(body));
                    if index > 1 && self.handlers.is_stopping() {
                        return send_tls_reply(&mut stream, &[], true);
                    }
                    close |= matches!(
                        admitted,
                        Err(Failure::InvalidRequest | Failure::UnsupportedVersion)
                    );
                    match admitted {
                        Ok(request) => request.forward(deadline)?,
                        Err(error) => Reply::local(protocol::response_frame(Err(error))?),
                    }
                }
            };
            close |=
                stream.conn.alpn_protocol() != Some(SESSION_ALPN) || self.handlers.is_stopping();
            stream.sock.deadline = Instant::now() + Duration::from_secs(1);
            reply.send(|parts| send_tls_reply(&mut stream, parts, close))?;
            if close {
                return Ok(());
            }
            // Bound how long an idle connection retains a global slot. A
            // following frame gets a full request deadline after its first byte.
            stream.sock.deadline = Instant::now() + self.timeout.min(Duration::from_secs(1));
            match stream.read_exact(&mut first) {
                Ok(()) => {}
                Err(error)
                    if matches!(
                        error.kind(),
                        io::ErrorKind::TimedOut | io::ErrorKind::UnexpectedEof
                    ) =>
                {
                    stream.sock.deadline = Instant::now() + Duration::from_secs(1);
                    return send_tls_reply(&mut stream, &[], true);
                }
                Err(error) => return Err(error),
            }
            deadline = Instant::now() + self.timeout;
        }
        unreachable!("last session exchange closes the connection");
    }

    fn reload_credentials(&self, path: &Path) -> Result<(), &'static str> {
        match &self.backend {
            Backend::Local(hosted) => hosted
                .reload_credentials(path)
                .map_err(|_| "rejected credential reload; previous policy retained"),
            Backend::Harbor(ingress) => ingress
                .reload_credentials(path)
                .map_err(|_| "credential reload rejected; ingress access disabled"),
        }
    }
}

fn finish_tls_reply(
    stream: &mut StreamOwned<ServerConnection, impl Read + Write>,
    parts: &[&[u8]],
) -> io::Result<()> {
    send_tls_reply(stream, parts, true)
}

fn send_tls_reply(
    stream: &mut StreamOwned<ServerConnection, impl Read + Write>,
    parts: &[&[u8]],
    close: bool,
) -> io::Result<()> {
    if stream.conn.is_handshaking() {
        stream.conn.complete_io(&mut stream.sock)?;
    }
    for mut bytes in parts.iter().copied() {
        while !bytes.is_empty() {
            let written = stream.conn.writer().write(bytes)?;
            bytes = &bytes[written..];
            if !bytes.is_empty() {
                if written == 0 && !stream.conn.wants_write() {
                    return Err(io::ErrorKind::WriteZero.into());
                }
                stream.flush()?;
            }
        }
    }
    // The TLS stream can send the final application record and the close
    // alert in a single vectored write, keeping that order on the wire.
    if close {
        stream.conn.send_close_notify();
    }
    stream.flush()
}

// The transport must be nonblocking. An operation waits only after WouldBlock.
struct DeadlineSocket<S> {
    socket: S,
    deadline: Instant,
}

fn remaining(deadline: Instant) -> io::Result<Duration> {
    let remaining = deadline.saturating_duration_since(Instant::now());
    if remaining.is_zero() {
        return Err(io::Error::new(
            io::ErrorKind::TimedOut,
            "connection deadline exceeded",
        ));
    }
    Ok(remaining)
}

impl<S: AsFd> DeadlineSocket<S> {
    fn transfer(
        &mut self,
        interest: PollFlags,
        mut operation: impl FnMut(&mut S) -> io::Result<usize>,
    ) -> io::Result<usize> {
        loop {
            remaining(self.deadline)?;
            match operation(&mut self.socket) {
                Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => {
                    self.wait_ready(interest)?;
                }
                result => return result,
            }
        }
    }

    fn wait_ready(&self, interest: PollFlags) -> io::Result<()> {
        let mut fds = [PollFd::new(&self.socket, interest)];
        loop {
            let left = remaining(self.deadline)?;
            let timeout = rustix::event::Timespec {
                tv_sec: left.as_secs() as _,
                tv_nsec: left.subsec_nanos().into(),
            };
            match poll(&mut fds, Some(&timeout)) {
                Ok(0) | Err(rustix::io::Errno::INTR) => continue,
                Ok(_) if fds[0].revents().contains(PollFlags::NVAL) => {
                    return Err(rustix::io::Errno::BADF.into());
                }
                // Hangup and error also let the next I/O report EOF or cause.
                Ok(_) => return Ok(()),
                Err(error) => return Err(error.into()),
            }
        }
    }
}

impl<S: AsFd + Read> Read for DeadlineSocket<S> {
    fn read(&mut self, bytes: &mut [u8]) -> io::Result<usize> {
        self.transfer(PollFlags::IN, |socket| socket.read(bytes))
    }
}

impl<S: AsFd + Write> Write for DeadlineSocket<S> {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        self.transfer(PollFlags::OUT, |socket| socket.write(bytes))
    }

    fn write_vectored(&mut self, buffers: &[IoSlice<'_>]) -> io::Result<usize> {
        if let [buffer] = buffers {
            return self.write(buffer);
        }
        self.transfer(PollFlags::OUT, |socket| socket.write_vectored(buffers))
    }

    fn flush(&mut self) -> io::Result<()> {
        self.socket.flush()
    }
}

const MAX_CONFIG_BYTES: u64 = 1024 * 1024;

fn read_json_file<T: serde::de::DeserializeOwned>(
    path: &Path,
) -> Result<T, Box<dyn std::error::Error>> {
    read_json(open_config_file(path)?)
}

// Omission preserves legacy configurations. Explicit null must not turn
// off the check when a deployment template fails to resolve a path.
fn configured_crl<'de, D: serde::Deserializer<'de>>(d: D) -> Result<Option<PathBuf>, D::Error> {
    <PathBuf as serde::Deserialize>::deserialize(d).map(Some)
}

fn open_config_file(path: &Path) -> Result<File, Box<dyn std::error::Error>> {
    use rustix::fs::{Mode, OFlags};
    let file = File::from(rustix::fs::open(
        path,
        OFlags::RDONLY | OFlags::NONBLOCK | OFlags::CLOEXEC,
        Mode::empty(),
    )?);
    if !file.metadata()?.is_file() {
        return Err("configuration must be a regular file".into());
    }
    Ok(file)
}

fn read_json<T: serde::de::DeserializeOwned>(file: File) -> Result<T, Box<dyn std::error::Error>> {
    Ok(serde_json::from_slice(&read_config_bytes(file)?)?)
}

fn read_config_bytes(file: File) -> Result<Vec<u8>, Box<dyn std::error::Error>> {
    let mut bytes = Vec::new();
    file.take(MAX_CONFIG_BYTES + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 > MAX_CONFIG_BYTES {
        return Err("configuration exceeds 1 MiB".into());
    }
    Ok(bytes)
}

fn run(
    path: &Path,
    single_project: bool,
    replication: Option<replication::Config>,
) -> Result<(), Box<dyn std::error::Error>> {
    let mut config: Config = read_json_file(path)?;
    if single_project {
        if config.projects.len() != 1 {
            return Err("--single-project requires exactly one configured project".into());
        }
        let parent = path.parent().unwrap_or_else(|| Path::new("."));
        config.tls_cert = parent.join(&config.tls_cert);
        config.tls_key = parent.join(&config.tls_key);
    }
    run_listener(
        Server::open(&config, single_project)?,
        config.bind,
        config.credentials_file.as_deref(),
        config.credentials_poll_ms.map(Duration::from_millis),
        replication,
    )
}

fn run_ingress(path: &Path) -> Result<(), Box<dyn std::error::Error>> {
    let config: harbor_ingress::Config = read_json_file(path)?;
    let server = Server {
        tls: ListenerTls::new(&config.tls_cert, &config.tls_key, true)?,
        backend: Backend::Harbor(config.open()?),
        connections: Arc::new(Admission::new(config.max_connections)),
        handlers: Handlers::default(),
        timeout: Duration::from_millis(config.timeout_ms),
    };
    run_listener(
        server,
        config.bind,
        Some(&config.credentials_file),
        Some(Duration::from_millis(config.credentials_poll_ms)),
        None,
    )
}

fn run_listener(
    server: Server,
    bind: std::net::SocketAddr,
    credentials_file: Option<&Path>,
    poll_interval: Option<Duration>,
    replication: Option<replication::Config>,
) -> Result<(), Box<dyn std::error::Error>> {
    let (signal, notify) = UnixStream::pair()?;
    signal_hook::low_level::pipe::register(SIGTERM, notify.try_clone()?)?;
    signal_hook::low_level::pipe::register(SIGINT, notify)?;
    let (mut reload, notify_reload) = UnixStream::pair()?;
    signal_hook::low_level::pipe::register(SIGHUP, notify_reload)?;
    let server = Arc::new(server);
    let _layout_watcher = match &server.backend {
        Backend::Harbor(ingress) => ingress.watch_layouts()?,
        Backend::Local(_) => None,
    };
    let listener = TcpListener::bind(bind)?;
    listener.set_nonblocking(true)?;
    let _replication = replication
        .map(|config| replication::Listener::start(Arc::clone(&server), config))
        .transpose()?;
    let mut idle_task = server.start_idle_reaper()?;
    #[cfg(feature = "packed-sql")]
    let _packed_maintenance = server.start_packed_maintenance()?;
    notify_ready()?;
    println!("READY {}", listener.local_addr()?);
    io::stdout().flush()?;

    let result = accept_until_signal(
        &server,
        &listener,
        &signal,
        &mut reload,
        credentials_file,
        poll_interval,
    );
    drop(listener);
    server.handlers.stop();
    // Keep owning the stores until every admitted request releases its slot,
    // including a committed write still sending its response.
    while !server.connections.is_idle() {
        std::thread::sleep(Duration::from_millis(10));
    }
    // An idle scan may own the last store handle and be joining a worker
    // outside the lifecycle lock. Wait for it before inspecting the stores.
    let mut shutdown = idle_task.as_mut().map_or(Ok(()), project::IdleTask::stop);
    // Economy data runs a maintenance worker: stop and join it before exit.
    if let Backend::Local(hosted) = &server.backend {
        for project in hosted.projects.values() {
            if !project.close_economy_data(Duration::from_secs(30)) {
                shutdown = Err(io::Error::other(
                    "economy data still in use at shutdown; its worker was not joined",
                ));
            }
        }
    }
    result?;
    shutdown?;
    Ok(())
}

fn accept_until_signal(
    server: &Arc<Server>,
    listener: &TcpListener,
    signal: &UnixStream,
    reload: &mut UnixStream,
    credentials_file: Option<&Path>,
    poll_interval: Option<Duration>,
) -> io::Result<()> {
    let mut poll_due = poll_interval.map(|interval| Instant::now() + interval);
    let mut seen_policy = None;
    loop {
        let mut fds = [
            PollFd::new(signal, PollFlags::IN),
            PollFd::new(reload, PollFlags::IN),
            PollFd::new(listener, PollFlags::IN),
        ];
        let timeout = poll_due.map(|when| {
            let delay = when.saturating_duration_since(Instant::now());
            rustix::event::Timespec {
                tv_sec: delay.as_secs() as _,
                tv_nsec: delay.subsec_nanos().into(),
            }
        });
        match poll(&mut fds, timeout.as_ref()) {
            Ok(_) => {}
            Err(rustix::io::Errno::INTR) => continue,
            Err(error) => return Err(error.into()),
        }
        if !fds[0].revents().is_empty() {
            return Ok(());
        }
        let flush_reload = !fds[1].revents().is_empty();
        let accept = !fds[2].revents().is_empty();
        if flush_reload {
            let mut bytes = [0; 256];
            let _ = reload.read(&mut bytes)?;
            if let Some(path) = credentials_file {
                match server.reload_credentials(path) {
                    Ok(()) => eprintln!("emda-server credential policy reloaded"),
                    Err(message) => {
                        seen_policy = None;
                        eprintln!("emda-server {message}");
                    }
                }
            }
            // A broken replacement identity must never prevent policy revocation.
            match server.tls.reload() {
                Ok(()) => eprintln!("emda-server listener TLS configuration reloaded"),
                Err(_) => eprintln!(
                    "emda-server listener TLS reload failed, keeping previous configuration"
                ),
            }
        }
        if let (Some(due), Some(interval), Some(path)) = (poll_due, poll_interval, credentials_file)
        {
            if Instant::now() >= due {
                poll_due = Some(Instant::now() + interval);
                let current = std::fs::metadata(path).ok().map(|meta| {
                    (
                        meta.dev(),
                        meta.ino(),
                        meta.len(),
                        meta.mtime(),
                        meta.mtime_nsec(),
                    )
                });
                let is_ingress = matches!(&server.backend, Backend::Harbor(_));
                if seen_policy != Some(current) && (current.is_some() || is_ingress) {
                    match server.reload_credentials(path) {
                        Ok(()) => {
                            seen_policy = Some(current);
                            eprintln!("emda-server credential policy reloaded");
                        }
                        Err(message) => {
                            if is_ingress {
                                seen_policy = Some(current);
                            }
                            eprintln!("emda-server {message}");
                        }
                    }
                }
            }
        }
        if !accept {
            continue;
        }
        match listener.accept() {
            Ok((socket, _)) => {
                if let Err(error) = server.accept(socket) {
                    eprintln!("emda-server could not start a client handler: {error}");
                    std::thread::sleep(Duration::from_millis(100));
                }
            }
            Err(error)
                if matches!(
                    error.kind(),
                    io::ErrorKind::Interrupted
                        | io::ErrorKind::WouldBlock
                        | io::ErrorKind::ConnectionAborted
                        | io::ErrorKind::ConnectionReset
                ) => {}
            Err(error)
                if matches!(error.raw_os_error(),
                Some(raw) if raw == rustix::io::Errno::MFILE.raw_os_error()
                    || raw == rustix::io::Errno::NFILE.raw_os_error()) =>
            {
                std::thread::sleep(Duration::from_millis(100));
            }
            Err(error) => return Err(error),
        }
    }
}

#[cfg(target_os = "linux")]
fn notify_ready() -> io::Result<()> {
    use std::os::linux::net::SocketAddrExt;
    use std::os::unix::ffi::OsStrExt;
    use std::os::unix::net::{SocketAddr, UnixDatagram};
    let Some(path) = std::env::var_os("NOTIFY_SOCKET") else {
        return Ok(());
    };
    let address = match path.as_bytes().strip_prefix(b"@") {
        Some(name) => SocketAddr::from_abstract_name(name)?,
        None => SocketAddr::from_pathname(path)?,
    };
    UnixDatagram::unbound()?.send_to_addr(b"READY=1", &address)?;
    Ok(())
}

#[cfg(not(target_os = "linux"))]
fn notify_ready() -> io::Result<()> {
    Ok(())
}

fn main() -> ExitCode {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if let [arg] = args.as_slice() {
        if arg == "--version" {
            println!("emda-server {}", env!("CARGO_PKG_VERSION"));
            return ExitCode::SUCCESS;
        }
    }
    if let [command, config] = args.as_slice() {
        if command == "harbor-ingress" {
            return match run_ingress(Path::new(config)) {
                Ok(()) => ExitCode::SUCCESS,
                Err(error) => {
                    eprintln!("emda-server harbor-ingress: {error}");
                    ExitCode::FAILURE
                }
            };
        }
    }
    if let [command, rest @ ..] = args.as_slice() {
        if command == "prepare-economy-data" {
            return match project::prepare_economy_data(rest) {
                Ok(()) => ExitCode::SUCCESS,
                Err(error) => {
                    eprintln!("emda-server prepare-economy-data: {error}");
                    ExitCode::FAILURE
                }
            };
        }
        if command == "verify-plain-log" {
            return match project::verify_plain_log(rest) {
                Ok(()) => ExitCode::SUCCESS,
                Err(error) => {
                    eprintln!("emda-server verify-plain-log: {error}");
                    ExitCode::FAILURE
                }
            };
        }
        if command == "rebuild-economy-data" {
            return match project::rebuild_economy_data(rest) {
                Ok(()) => ExitCode::SUCCESS,
                Err(error) => {
                    eprintln!("emda-server rebuild-economy-data: {error}");
                    ExitCode::FAILURE
                }
            };
        }
        #[cfg(feature = "packed-sql")]
        if command == "prepare-packed-sql" {
            return match project::prepare_packed_sql(rest) {
                Ok(()) => ExitCode::SUCCESS,
                Err(error) => {
                    eprintln!("emda-server prepare-packed-sql: {error}");
                    ExitCode::FAILURE
                }
            };
        }
        if command == "replication-fetch" || command == "replication-freeze" {
            let result = if command == "replication-freeze" {
                replication::freeze(rest)
            } else {
                replication::fetch(rest)
            };
            return match result {
                Ok(code) => code,
                Err(error) => {
                    eprintln!("emda-server {}: {error}", command.to_string_lossy());
                    replication::fetch_failure_code(error.as_ref())
                }
            };
        }
        if command == "keys"
            || command == "key-api"
            || command == "key-api-tls"
            || command == "key-accounts"
            || command == "encrypted-backup"
            || command == "encrypted-restore"
            || command == "encrypted-checkpoint"
            || command == "project-maintenance"
            || command == "kv-reshard"
            || command == "kv-reshard-checkpoints"
            || command == "kv-reshard-catch-up"
            || command == "kv-reshard-cutover"
            || command == "kv-reshard-retire"
            || command == "kv-reshard-intent"
            || command == "kv-reshard-activate"
            || command == "encrypted-verify"
            || command == "encrypted-restore-at"
            || command == "encrypted-project-backup"
            || command == "encrypted-project-restore"
            || command == "encrypted-project-restore-at"
            || command == "encrypted-project-replica-restore-at"
            || command == "encrypted-project-checkpoint-info"
            || command == "encrypted-project-checkpoint-verify"
            || command == "encrypted-segment-export"
            || command == "encrypted-segment-apply"
        {
            let result = if command == "keys" {
                project::keys::run(rest)
            } else if command == "key-accounts" {
                project::key_api::manage_accounts(rest)
            } else if command == "project-maintenance" {
                maintenance::run(rest)
            } else if command == "kv-reshard" {
                reshard::run(rest)
            } else if command == "kv-reshard-checkpoints" {
                reshard::run_checkpoints(rest)
            } else if command == "kv-reshard-catch-up" {
                reshard::run_advance(rest)
            } else if command == "kv-reshard-cutover" {
                reshard::run_cutover(rest)
            } else if command == "kv-reshard-retire" {
                reshard::run_retire(rest)
            } else if command == "kv-reshard-intent" || command == "kv-reshard-activate" {
                reshard::run_activate(rest, command == "kv-reshard-intent")
            } else if command == "encrypted-verify" {
                encrypted_backup::verify(rest)
            } else if command == "encrypted-project-checkpoint-info" {
                encrypted_backup::project_checkpoint_info(rest)
            } else if command == "encrypted-project-checkpoint-verify" {
                encrypted_backup::project_checkpoint_verify(rest)
            } else if command == "encrypted-restore-at" {
                encrypted_backup::restore_at(rest)
            } else if command == "encrypted-project-restore-at"
                || command == "encrypted-project-replica-restore-at"
            {
                encrypted_backup::project_restore_at(
                    rest,
                    command == "encrypted-project-replica-restore-at",
                )
            } else if command == "encrypted-segment-export" || command == "encrypted-segment-apply"
            {
                encrypted_backup::segment(rest, command == "encrypted-segment-apply")
            } else if command == "encrypted-project-backup"
                || command == "encrypted-project-restore"
            {
                encrypted_backup::project_archive(rest, command == "encrypted-project-restore")
            } else if command == "encrypted-backup"
                || command == "encrypted-restore"
                || command == "encrypted-checkpoint"
            {
                encrypted_backup::run(rest, command)
            } else {
                project::key_api::run(rest, command == "key-api-tls")
            };
            return match result {
                Ok(()) => ExitCode::SUCCESS,
                Err(error) => {
                    eprintln!("emda-server {}: {error}", command.to_string_lossy());
                    ExitCode::FAILURE
                }
            };
        }
    }
    let (config, single_project, replication) = match args.as_slice() {
        [flag, config] if flag == "--single-project" => (config, true, None),
        [flag, replication, config] if flag == "--replication" => {
            match read_json_file(Path::new(replication)) {
                Ok(replication) => (config, true, Some(replication)),
                Err(error) => {
                    eprintln!("emda-server replication configuration: {error}");
                    return ExitCode::FAILURE;
                }
            }
        }
        [config]
            if config != "--single-project"
                && config != "harbor-ingress"
                && config != "--replication" =>
        {
            (config, false, None)
        }
        _ => {
            eprintln!(
                "usage: emda-server [--single-project | --replication <replication.json>] <config.json>, emda-server harbor-ingress <config.json>, emda-server keys <config.json> <command> ..., or emda-server --version"
            );
            return ExitCode::FAILURE;
        }
    };
    match run(Path::new(config), single_project, replication) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("emda-server startup or listener failure: {error}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod deadline_socket_tests {
    use super::*;

    #[test]
    fn waiting_read_keeps_its_deadline_and_peer_close_is_eof() {
        let (socket, peer) = UnixStream::pair().unwrap();
        socket.set_nonblocking(true).unwrap();
        let deadline = Instant::now() + Duration::from_millis(25);
        let mut connection = DeadlineSocket { socket, deadline };
        let mut byte = [0];
        assert_eq!(
            connection.read(&mut byte).unwrap_err().kind(),
            io::ErrorKind::TimedOut
        );
        assert!(Instant::now() >= deadline);
        drop(peer);
        connection.deadline = Instant::now() + Duration::from_secs(3);
        assert_eq!(connection.read(&mut byte).unwrap(), 0);
    }

    #[test]
    fn backpressured_write_keeps_its_deadline() {
        let (mut socket, _peer) = UnixStream::pair().unwrap();
        socket.set_nonblocking(true).unwrap();
        rustix::net::sockopt::set_socket_send_buffer_size(&socket, 4096).unwrap();
        let block = [0; 4096];
        loop {
            match socket.write(&block) {
                Ok(written) => assert!(written > 0),
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => break,
                Err(error) => panic!("{error}"),
            }
        }

        let deadline = Instant::now() + Duration::from_millis(25);
        let mut connection = DeadlineSocket { socket, deadline };
        assert_eq!(
            connection.write(b"still full").unwrap_err().kind(),
            io::ErrorKind::TimedOut
        );
        assert!(Instant::now() >= deadline);
    }

    #[test]
    fn vectored_writes_keep_order_and_respect_the_deadline() {
        let (socket, mut peer) = UnixStream::pair().unwrap();
        socket.set_nonblocking(true).unwrap();
        let mut connection = DeadlineSocket {
            socket,
            deadline: Instant::now() + Duration::from_secs(3),
        };
        let records = [IoSlice::new(b"header"), IoSlice::new(b"body")];
        assert_eq!(connection.write_vectored(&records).unwrap(), 10);
        let mut bytes = [0; 10];
        peer.read_exact(&mut bytes).unwrap();
        assert_eq!(&bytes, b"headerbody");
        connection.deadline = Instant::now();
        assert_eq!(
            connection.write_vectored(&records).unwrap_err().kind(),
            io::ErrorKind::TimedOut
        );
        peer.set_nonblocking(true).unwrap();
        assert_eq!(
            peer.read(&mut bytes).unwrap_err().kind(),
            io::ErrorKind::WouldBlock
        );
    }
}
