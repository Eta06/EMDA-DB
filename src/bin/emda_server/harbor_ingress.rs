use crate::project::{
    Admission, CredentialBook, Permit, authenticate, load_credential_file, validate_id,
};
use crate::protocol::{self, Failure};
use crate::{DeadlineSocket, remaining};
use parking_lot::RwLock;
use rustix::event::{PollFd, PollFlags, Timespec, poll};
use rustix::io::Errno;
use rustix::net::{self, AddressFamily, SocketAddrUnix, SocketFlags, SocketType};
use rustls::pki_types::{CertificateDer, CertificateRevocationListDer, ServerName, pem::PemObject};
use rustls::{ClientConfig, ClientConnection, StreamOwned};
use serde::Deserialize;
use std::collections::{HashMap, HashSet};
use std::io;
use std::net::SocketAddr;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Instant;

mod kv_routes;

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
    #[serde(default)]
    kv_groups: Vec<kv_routes::GroupConfig>,
}

#[derive(Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
struct ProjectConfig {
    id: String,
    socket: PathBuf,
    router_uid: Option<u32>,
    max_in_flight: Option<usize>,
    server_name: String,
    ca_file: PathBuf,
    #[serde(
        default,
        deserialize_with = "crate::configured_crl",
        skip_serializing_if = "Option::is_none"
    )]
    worker_crl: Option<PathBuf>,
    #[serde(
        default,
        deserialize_with = "crate::configured_crl",
        skip_serializing_if = "Option::is_none"
    )]
    worker_issuer_crl: Option<PathBuf>,
}

// Order matters when an active layout is replaced.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum CrlPolicy {
    Disabled,
    Leaf,
    Chain,
}

impl ProjectConfig {
    fn crl_policy(&self) -> CrlPolicy {
        if self.worker_issuer_crl.is_some() {
            CrlPolicy::Chain
        } else if self.worker_crl.is_some() {
            CrlPolicy::Leaf
        } else {
            CrlPolicy::Disabled
        }
    }
}

struct Route {
    socket: SocketAddrUnix,
    server_name: ServerName<'static>,
    tls: Arc<ClientConfig>,
    admission: Arc<Admission>,
}

pub struct Ingress {
    routes: HashMap<String, Arc<Route>>,
    groups: HashMap<String, Arc<kv_routes::Group>>,
    credentials: RwLock<CredentialBook>,
}

pub struct Admitted {
    route: Arc<Route>,
    body: Vec<u8>,
    permit: Permit,
}

impl Admitted {
    pub fn forward(self, deadline: Instant) -> io::Result<crate::Reply> {
        let result = self.route.forward(&self.body, deadline);
        // Release the request buffer and route before the downstream send.
        crate::Reply::forwarded(result, self.permit)
    }
}

impl Config {
    pub fn open(&self) -> Result<Ingress, Box<dyn std::error::Error>> {
        let count = self.projects.len() + self.kv_groups.len();
        if !(1..=128).contains(&self.max_connections)
            || !(100..=300_000).contains(&self.timeout_ms)
            || !(100..=60_000).contains(&self.credentials_poll_ms)
            || !(1..=128).contains(&count)
        {
            return Err("invalid ingress limits".into());
        }
        let mut routes = HashMap::new();
        let mut sockets = HashSet::new();
        let shared = count > 1;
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
            let limit = self.capacity(project.max_in_flight, shared)?;
            routes.insert(project.id.clone(), Arc::new(Route::open(project, limit)?));
        }
        let mut groups = HashMap::new();
        for group in &self.kv_groups {
            validate_id(&group.id)?;
            if routes.contains_key(&group.id) || groups.contains_key(&group.id) {
                return Err("invalid or duplicate ingress group".into());
            }
            let limit = self.capacity(group.max_in_flight, shared)?;
            groups.insert(
                group.id.clone(),
                Arc::new(kv_routes::Group::open(group, limit)?),
            );
        }
        let credentials = load_credential_file(
            &self.credentials_file,
            routes.keys().chain(groups.keys()).map(String::as_str),
        )?;
        Ok(Ingress {
            routes,
            groups,
            credentials: RwLock::new(credentials),
        })
    }

    fn capacity(&self, limit: Option<usize>, shared: bool) -> Result<usize, &'static str> {
        let default = if shared {
            self.max_connections / 2
        } else {
            self.max_connections
        };
        let limit = limit.unwrap_or(default);
        if limit == 0 || limit > self.max_connections || (shared && limit == self.max_connections) {
            return Err("project ingress capacity must leave a connection slot for other projects");
        }
        Ok(limit)
    }
}

impl Ingress {
    pub fn reload_credentials(&self, path: &Path) -> Result<(), Box<dyn std::error::Error>> {
        match load_credential_file(
            path,
            self.routes
                .keys()
                .chain(self.groups.keys())
                .map(String::as_str),
        ) {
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

    pub fn admit(&self, body: Vec<u8>) -> Result<Admitted, Failure> {
        let request = protocol::parse_request(&body)?;
        if request.version != protocol::VERSION {
            return Err(Failure::UnsupportedVersion);
        }
        let credential = {
            let book = self.credentials.read();
            Arc::clone(authenticate(
                &book,
                &request.project,
                &request.credential,
                &request.token,
            )?)
        };
        let group = self.groups.get(&request.project);
        credential.authorize_route(&request.operation, group.is_some())?;
        if let Some(group) = group {
            return group.admit(request);
        }
        let route = Arc::clone(
            self.routes
                .get(&request.project)
                .ok_or(Failure::Unauthorized)?,
        );
        let permit = route.admission.enter().ok_or(Failure::Busy)?;
        Ok(Admitted {
            route,
            body,
            permit,
        })
    }

    pub fn watch_layouts(&self) -> io::Result<Option<kv_routes::Watcher>> {
        kv_routes::Watcher::start(self.groups.values().cloned().collect())
    }
}

impl Route {
    fn open(config: &ProjectConfig, limit: usize) -> Result<Self, Box<dyn std::error::Error>> {
        if !config.socket.is_absolute() {
            return Err("router socket path must be absolute".into());
        }
        let parent = config
            .socket
            .parent()
            .ok_or("router requires a private directory")?;
        let info = parent.symlink_metadata()?;
        let (uid, mode) = match config.router_uid {
            Some(uid) => (uid, 0o2710),
            None => (rustix::process::geteuid().as_raw(), 0o700),
        };
        if !info.is_dir() || info.uid() != uid || info.permissions().mode() & 0o7777 != mode {
            return Err("router socket directory ownership or permissions are invalid".into());
        }
        let (roots, window) = crate::trust_window::TrustWindow::load(
            CertificateDer::pem_reader_iter(crate::open_config_file(&config.ca_file)?),
        )?;
        let provider = Arc::new(crate::tls_provider(true));
        let builder = ClientConfig::builder_with_provider(Arc::clone(&provider))
            .with_protocol_versions(&[&rustls::version::TLS13])?;
        let mut tls = if let Some(path) = &config.worker_crl {
            let bytes = crate::read_config_bytes(crate::open_config_file(path)?)?;
            let verifier = rustls::client::WebPkiServerVerifier::builder_with_provider(
                Arc::new(roots),
                provider,
            )
            .enforce_revocation_expiration();
            let verifier = if let Some(issuer) = &config.worker_issuer_crl {
                use x509_cert::{crl::CertificateList, der::Decode};
                let other = crate::read_config_bytes(crate::open_config_file(issuer)?)?;
                let issuer_name = |der: &[u8]| {
                    CertificateList::from_der(der)
                        .map(|list| list.tbs_cert_list.issuer)
                        .map_err(|_| "invalid worker chain CRL")
                };
                if issuer_name(&bytes)? == issuer_name(&other)? {
                    return Err("worker chain CRLs must have distinct issuers".into());
                }
                // Keep rustls's full-chain checks and rejection of unknown status.
                verifier.with_crls([bytes.into(), other.into()])
            } else {
                verifier
                    .with_crls([CertificateRevocationListDer::from(bytes)])
                    .only_check_end_entity_revocation()
            }
            .build()?;
            builder.with_webpki_verifier(verifier).with_no_client_auth()
        } else if config.worker_issuer_crl.is_some() {
            return Err("worker_issuer_crl requires worker_crl".into());
        } else {
            builder.with_root_certificates(roots).with_no_client_auth()
        };
        tls.time_provider = Arc::new(window);
        tls.resumption = rustls::client::Resumption::disabled();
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
    Ok(UnixStream::from(fd))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{Value, json};

    #[test]
    fn worker_crl_round_trips_and_rejects_explicit_null() {
        let mut route = json!({"id":"app", "socket":"/router",
            "server_name":"localhost", "ca_file":"/ca.pem"});
        let legacy: ProjectConfig = serde_json::from_value(route.clone()).unwrap();
        assert!(
            serde_json::to_value(legacy)
                .unwrap()
                .get("worker_crl")
                .is_none()
        );
        route["worker_crl"] = Value::Null;
        assert!(serde_json::from_value::<ProjectConfig>(route.clone()).is_err());
        route["worker_crl"] = json!("/worker.der");
        route["worker_issuer_crl"] = Value::Null;
        assert!(serde_json::from_value::<ProjectConfig>(route.clone()).is_err());
        route["worker_issuer_crl"] = json!("/root.der");
        let configured: ProjectConfig = serde_json::from_value(route.clone()).unwrap();
        assert_eq!(
            serde_json::to_value(&configured).unwrap()["worker_issuer_crl"],
            route["worker_issuer_crl"]
        );
        assert_eq!(
            serde_json::to_value(&configured).unwrap()["worker_crl"],
            route["worker_crl"]
        );
    }
}
