use crate::project::{
    Admission, CredentialBook, Permit, authenticate, load_credential_file, validate_id,
};
use crate::protocol::{self, Failure};
use crate::{DeadlineSocket, remaining};
use parking_lot::RwLock;
use rustix::event::{PollFd, PollFlags, Timespec, poll};
use rustix::io::Errno;
use rustix::net::{self, AddressFamily, SocketAddrUnix, SocketFlags, SocketType};
use rustls::pki_types::{CertificateDer, ServerName, pem::PemObject};
use rustls::{ClientConfig, ClientConnection, RootCertStore, StreamOwned};
use serde::Deserialize;
use std::collections::{HashMap, HashSet};
use std::io::{self, Read};
use std::net::SocketAddr;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Instant;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub bind: SocketAddr,
    pub tls_cert: PathBuf,
    pub tls_key: PathBuf,
    pub max_connections: usize,
    pub timeout_ms: u64,
    pub credentials_file: PathBuf,
    pub credentials_poll_ms: u64,
    projects: Vec<ProjectConfig>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ProjectConfig {
    id: String,
    socket: PathBuf,
    router_uid: Option<u32>,
    max_in_flight: Option<usize>,
    server_name: String,
    ca_file: PathBuf,
}

struct Route {
    socket: SocketAddrUnix,
    server_name: ServerName<'static>,
    tls: Arc<ClientConfig>,
    admission: Arc<Admission>,
}

pub struct Ingress {
    routes: HashMap<String, Route>,
    credentials: RwLock<CredentialBook>,
}

pub struct Admitted<'a> {
    route: &'a Route,
    body: Vec<u8>,
    _permit: Permit,
}

impl Admitted<'_> {
    pub fn forward(&self, deadline: Instant) -> Result<Vec<u8>, Failure> {
        self.route.forward(&self.body, deadline)
    }
}

impl Config {
    pub fn open(&self) -> Result<Ingress, Box<dyn std::error::Error>> {
        if !(1..=128).contains(&self.max_connections)
            || !(100..=300_000).contains(&self.timeout_ms)
            || !(100..=60_000).contains(&self.credentials_poll_ms)
            || !(1..=128).contains(&self.projects.len())
        {
            return Err("invalid ingress limits".into());
        }
        let mut routes = HashMap::new();
        let mut sockets = HashSet::new();
        let shared = self.projects.len() > 1;
        if shared && self.max_connections < 2 {
            return Err("shared ingress requires at least two connection slots".into());
        }
        for project in &self.projects {
            validate_id(&project.id)?;
            if routes.contains_key(&project.id)
                || !project.socket.is_absolute()
                || !sockets.insert(&project.socket)
            {
                return Err("invalid or duplicate ingress route".into());
            }
            let parent = project
                .socket
                .parent()
                .ok_or("router requires a private directory")?;
            let info = parent.symlink_metadata()?;
            let (uid, mode) = match project.router_uid {
                Some(uid) => (uid, 0o2710),
                None => (rustix::process::geteuid().as_raw(), 0o700),
            };
            if !info.is_dir() || info.uid() != uid || info.permissions().mode() & 0o7777 != mode {
                return Err("router socket directory ownership or permissions are invalid".into());
            }
            let default_limit = if shared {
                self.max_connections / 2
            } else {
                self.max_connections
            };
            let limit = project.max_in_flight.unwrap_or(default_limit);
            if limit == 0
                || limit > self.max_connections
                || (shared && limit == self.max_connections)
            {
                return Err(
                    "project ingress capacity must leave a connection slot for other projects"
                        .into(),
                );
            }
            routes.insert(project.id.clone(), Route::open(project, limit)?);
        }
        let credentials =
            load_credential_file(&self.credentials_file, routes.keys().map(String::as_str))?;
        Ok(Ingress {
            routes,
            credentials: RwLock::new(credentials),
        })
    }
}

impl Ingress {
    pub fn reload_credentials(&self, path: &Path) -> Result<(), Box<dyn std::error::Error>> {
        match load_credential_file(path, self.routes.keys().map(String::as_str)) {
            Ok(book) => {
                let previous = std::mem::replace(&mut *self.credentials.write(), book);
                drop(previous);
                Ok(())
            }
            Err(error) => {
                self.credentials.write().clear();
                Err(error)
            }
        }
    }

    pub fn read_admitted(
        &self,
        stream: &mut impl Read,
    ) -> io::Result<Result<Admitted<'_>, Failure>> {
        Ok(protocol::read_frame(stream)?.and_then(|body| {
            let request = protocol::parse_request(&body)?;
            if request.version != protocol::VERSION {
                return Err(Failure::UnsupportedVersion);
            }
            let route = self
                .routes
                .get(&request.project)
                .ok_or(Failure::Unauthorized)?;
            authenticate(
                &self.credentials.read(),
                &request.project,
                &request.credential,
                &request.token,
            )?;
            let permit = route.admission.enter().ok_or(Failure::Busy)?;
            Ok(Admitted {
                route,
                body,
                _permit: permit,
            })
        }))
    }
}

impl Route {
    fn open(config: &ProjectConfig, limit: usize) -> Result<Self, Box<dyn std::error::Error>> {
        let mut roots = RootCertStore::empty();
        for certificate in CertificateDer::pem_file_iter(&config.ca_file)? {
            roots.add(certificate?)?;
        }
        if roots.is_empty() {
            return Err("worker CA file has no certificates".into());
        }
        let tls = ClientConfig::builder_with_provider(Arc::new(crate::tls_provider(true)))
            .with_protocol_versions(&[&rustls::version::TLS13])?
            .with_root_certificates(roots)
            .with_no_client_auth();
        Ok(Self {
            socket: SocketAddrUnix::new(&config.socket)?,
            server_name: ServerName::try_from(config.server_name.clone())?,
            tls: Arc::new(tls),
            admission: Arc::new(Admission::new(limit)),
        })
    }

    fn forward(&self, body: &[u8], deadline: Instant) -> Result<Vec<u8>, Failure> {
        let socket = connect(&self.socket, deadline).map_err(|_| Failure::Unavailable)?;
        let mut socket = DeadlineSocket { socket, deadline };
        let mut tls = ClientConnection::new(Arc::clone(&self.tls), self.server_name.clone())
            .map_err(|_| Failure::Unavailable)?;
        tls.set_buffer_limit(Some(protocol::MAX_FRAME));
        while tls.is_handshaking() {
            tls.complete_io(&mut socket)
                .map_err(|_| Failure::Unavailable)?;
        }
        let mut upstream = StreamOwned::new(tls, socket);
        // After sending starts, a disconnect can hide a committed mutation.
        protocol::write_frame(&mut upstream, body).map_err(|_| Failure::OutcomeUnknown)?;
        protocol::read_frame(&mut upstream)
            .ok()
            .and_then(Result::ok)
            .ok_or(Failure::OutcomeUnknown)
    }
}

fn connect(address: &SocketAddrUnix, deadline: Instant) -> io::Result<UnixStream> {
    remaining(deadline)?;
    #[cfg(not(target_vendor = "apple"))]
    let flags = SocketFlags::CLOEXEC | SocketFlags::NONBLOCK;
    #[cfg(target_vendor = "apple")]
    let flags = SocketFlags::empty();
    let fd = net::socket_with(AddressFamily::UNIX, SocketType::STREAM, flags, None)?;
    #[cfg(target_vendor = "apple")]
    {
        rustix::io::fcntl_setfd(&fd, rustix::io::FdFlags::CLOEXEC)?;
        rustix::io::ioctl_fionbio(&fd, true)?;
    }
    match net::connect(&fd, address) {
        Ok(()) => {}
        Err(Errno::INPROGRESS) => loop {
            let left = remaining(deadline)?;
            let timeout = Timespec {
                tv_sec: left.as_secs() as _,
                tv_nsec: left.subsec_nanos().into(),
            };
            match poll(&mut [PollFd::new(&fd, PollFlags::OUT)], Some(&timeout)) {
                Ok(0) | Err(Errno::INTR) => continue,
                Ok(_) => {
                    net::sockopt::socket_error(&fd)??;
                    break;
                }
                Err(error) => return Err(error.into()),
            }
        },
        Err(error) => return Err(error.into()),
    }
    let socket = UnixStream::from(fd);
    socket.set_nonblocking(false)?;
    Ok(socket)
}
