//! Host-local control plane for delegated project API key management.

use super::Admission;
use super::{
    Config, CredentialConfig, CredentialScope, Role, config_error, decode_secret, keys, validate_id,
};
use crate::{DeadlineSocket, finish_tls_reply};
use fs2::FileExt;
use rustix::event::{PollFd, PollFlags, poll};
use rustix::fs::{Mode, OFlags};
use rustls::{ServerConfig, ServerConnection, StreamOwned};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::ffi::OsString;
use std::fs::{self, File, Permissions};
use std::io::{self, Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use subtle::ConstantTimeEq;

#[path = "key_api/federation.rs"]
mod federation;

const MAX_REQUEST: usize = 64 * 1024;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct IdentityFile {
    accounts: Vec<Account>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    federation: Option<federation::Federation>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Account {
    id: String,
    token_sha256: String,
    expires_unix_seconds: u64,
    projects: HashMap<String, Grant>,
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum Grant {
    List,
    ManageRead,
    ManageWrite,
}

impl Grant {
    fn allows(self, role: Role) -> bool {
        match self {
            Self::List => false,
            Self::ManageRead => role == Role::Read,
            Self::ManageWrite => role <= Role::Write,
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    account: Option<String>,
    token: String,
    project: String,
    operation: Action,
}

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Action {
    List,
    Issue {
        id: String,
        role: Role,
        expires_unix_seconds: u64,
        #[serde(default, deserialize_with = "super::deserialize_scope")]
        scope: Option<CredentialScope>,
    },
    Rotate {
        id: String,
        expires_unix_seconds: u64,
    },
    Revoke {
        id: String,
    },
}

struct Authority {
    config: Config,
    identities: PathBuf,
    policy: PathBuf,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Gateway {
    bind: SocketAddr,
    tls_cert: PathBuf,
    tls_key: PathBuf,
    client_ca: PathBuf,
    #[serde(default, deserialize_with = "configured_crl")]
    client_crl: Option<PathBuf>,
    max_connections: usize,
    timeout_ms: u64,
}

// Omission preserves legacy configurations. Explicit null must not turn
// off the check when a deployment template fails to resolve a path.
fn configured_crl<'de, D: serde::Deserializer<'de>>(d: D) -> Result<Option<PathBuf>, D::Error> {
    PathBuf::deserialize(d).map(Some)
}

pub fn run(args: &[OsString], over_tls: bool) -> Result<(), Box<dyn std::error::Error>> {
    let [config, identities, policy, endpoint] = args else {
        return Err(config_error(
            "usage: emda-server key-api|key-api-tls <config.json> <accounts.json> <host-policy.json> <socket-or-gateway-config>",
        ).into());
    };
    let config: Config = crate::read_json_file(Path::new(config))?;
    if config.credentials_file.is_none() {
        return Err(config_error("key API requires configured live credentials").into());
    }
    let policy = PathBuf::from(policy);
    drop(keys::Policy::open(&config, &policy)?);
    let identities = PathBuf::from(identities);
    read_accounts(&config, &identities)?;
    let authority = Authority {
        config,
        identities,
        policy,
    };

    if over_tls {
        return run_tls(authority, Path::new(endpoint));
    }
    run_unix(&authority, Path::new(endpoint))
}

fn run_unix(authority: &Authority, socket: &Path) -> Result<(), Box<dyn std::error::Error>> {
    let parent = socket
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    super::ensure_private_directory(parent)?;
    let lock = File::from(rustix::fs::open(
        parent.join(".emda-key-api.lock"),
        OFlags::CREATE | OFlags::RDWR | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::RUSR | Mode::WUSR,
    )?);
    if !lock.metadata()?.is_file() {
        return Err(config_error("invalid key API listener lock").into());
    }
    lock.try_lock_exclusive()?;
    match fs::symlink_metadata(socket) {
        Ok(meta) => {
            use std::os::unix::fs::FileTypeExt;
            if !meta.file_type().is_socket() || meta.uid() != rustix::process::geteuid().as_raw() {
                return Err(config_error("socket path is occupied by another file").into());
            }
            // The directory lock excludes other instances of this API.
            match UnixStream::connect(socket) {
                Ok(_) => return Err(config_error("a listener already uses this socket").into()),
                Err(error) if error.kind() == io::ErrorKind::ConnectionRefused => {}
                Err(error) => return Err(error.into()),
            }
            fs::remove_file(socket)?;
        }
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error.into()),
    }
    let listener = UnixListener::bind(socket)?;
    fs::set_permissions(socket, Permissions::from_mode(0o600))?;
    println!("READY");
    io::stdout().flush()?;
    for stream in listener.incoming() {
        match stream {
            Ok(mut stream) => {
                let deadline = Instant::now() + Duration::from_secs(2);
                let body = response_body(authority, deadline, false, |buf| {
                    read_unix(&mut stream, buf, deadline)
                });
                if let Ok(body) = body {
                    let _ = stream.set_write_timeout(Some(Duration::from_secs(1)));
                    let _ = write_frame(&mut stream, &body);
                }
            }
            Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
            Err(error) => return Err(error.into()),
        }
    }
    Ok(())
}

fn read_accounts(config: &Config, path: &Path) -> Result<IdentityFile, Box<dyn std::error::Error>> {
    let file = File::from(rustix::fs::open(
        path,
        OFlags::RDONLY | OFlags::NONBLOCK | OFlags::CLOEXEC | OFlags::NOFOLLOW,
        Mode::empty(),
    )?);
    keys::check_operator_file(&file.metadata()?)?;
    let accounts: IdentityFile = crate::read_json(file)?;
    validate_accounts(config, &accounts)?;
    Ok(accounts)
}

fn validate_accounts(config: &Config, accounts: &IdentityFile) -> io::Result<()> {
    if accounts.accounts.len() > 128 {
        return Err(config_error("too many management accounts"));
    }
    let mut ids = HashSet::new();
    let mut digests = HashSet::new();
    for account in &accounts.accounts {
        validate_id(&account.id)?;
        let digest = decode_secret(&account.token_sha256)
            .ok_or_else(|| config_error("invalid management token digest"))?;
        if !ids.insert(&account.id)
            || !digests.insert(digest)
            || account.expires_unix_seconds == 0
            || account.projects.len() > 128
            || !account
                .projects
                .keys()
                .all(|id| config.projects.iter().any(|p| p.id == *id))
        {
            return Err(config_error("invalid management account configuration"));
        }
    }
    if let Some(federation) = &accounts.federation {
        federation.validate(config)?;
    }
    Ok(())
}

pub fn manage_accounts(args: &[OsString]) -> Result<(), Box<dyn std::error::Error>> {
    let [config, path, command, rest @ ..] = args else {
        return Err(config_error(
            "usage: emda-server key-accounts <config.json> <accounts.json> <command> ...",
        )
        .into());
    };
    let config: Config = crate::read_json_file(Path::new(config))?;
    let path = Path::new(path);
    let operator = keys::OperatorFile::open(path, true)?;
    let mut book = read_accounts(&config, path)?;
    if command
        .to_str()
        .is_some_and(|command| command.starts_with("federated-"))
    {
        let federation = book
            .federation
            .as_mut()
            .ok_or_else(|| config_error("management federation is not configured"))?;
        match (command.to_str(), rest) {
            (Some("federated-list"), []) => {
                let mut out = io::stdout().lock();
                for subject in federation.subjects() {
                    writeln!(out, "{}", serde_json::to_string(subject)?)?;
                }
                return Ok(());
            }
            (Some("federated-grant"), [grant]) => {
                let grant = crate::read_json_file(Path::new(grant))?;
                let now = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs();
                federation.grant(grant, now)?;
            }
            (Some("federated-revoke"), [sub, client]) => {
                let sub = sub.to_str().ok_or_else(|| config_error("invalid UTF-8 subject"))?;
                let client = client.to_str().ok_or_else(|| config_error("invalid UTF-8 client ID"))?;
                federation.revoke(sub, client)?;
            }
            _ => return Err(config_error(
                "expected federated-list, federated-grant <subject.json>, or federated-revoke <subject> <client-id>",
            ).into()),
        }
        validate_accounts(&config, &book)?;
        return operator.commit(&book);
    }
    let token = match (command.to_str(), rest) {
        (Some("list"), []) => {
            book.accounts.sort_unstable_by(|left, right| left.id.cmp(&right.id));
            let mut out = io::stdout().lock();
            for account in book.accounts {
                writeln!(out, "{}", json!({
                    "id":account.id, "expires_unix_seconds":account.expires_unix_seconds, "projects":account.projects
                }))?;
            }
            return Ok(());
        }
        (Some("issue"), [id, expiry, grants]) => {
            let id = keys::identifier(id)?;
            let expires_unix_seconds = keys::future_expiry(expiry)?;
            if book.accounts.iter().any(|account| account.id == id) {
                return Err(config_error("management account already exists").into());
            }
            let projects = crate::read_json_file(Path::new(grants))?;
            let (token, token_sha256) = keys::generate_token()?;
            book.accounts.push(Account { id: id.to_owned(), token_sha256, expires_unix_seconds, projects });
            Some(token)
        }
        (Some("rotate"), [id, expiry]) => {
            let id = keys::identifier(id)?;
            let expires = keys::future_expiry(expiry)?;
            let account = book.accounts.iter_mut().find(|account| account.id == id)
                .ok_or_else(|| config_error("management account does not exist"))?;
            let (token, digest) = keys::generate_token()?;
            account.expires_unix_seconds = expires;
            account.token_sha256 = digest;
            Some(token)
        }
        (Some("revoke"), [id]) => {
            let id = keys::identifier(id)?;
            let index = book.accounts.iter().position(|account| account.id == id)
                .ok_or_else(|| config_error("management account does not exist"))?;
            book.accounts.remove(index);
            None
        }
        _ => return Err(config_error("expected list, issue <id> <expiry> <grants.json>, rotate <id> <expiry>, or revoke <id>").into()),
    };
    validate_accounts(&config, &book)?;
    operator.commit(&book)?;
    if let Some(token) = token {
        writeln!(io::stdout().lock(), "{token}")?;
    }
    Ok(())
}

fn run_tls(authority: Authority, path: &Path) -> Result<(), Box<dyn std::error::Error>> {
    let gateway: Gateway = crate::read_json_file(path)?;
    if !(1..=128).contains(&gateway.max_connections)
        || !(100..=60_000).contains(&gateway.timeout_ms)
    {
        return Err(config_error("invalid key API connection limits").into());
    }
    let parent = path.parent().unwrap_or_else(|| Path::new("."));
    // Pin the paths and revocation policy at startup. SIGHUP replaces the
    // entire TLS configuration for subsequent accepts, never individual parts.
    let crl = gateway.client_crl.map(|path| parent.join(path));
    let load_tls = || {
        crate::load_server_tls(
            &parent.join(&gateway.tls_cert),
            &parent.join(&gateway.tls_key),
            true,
            Some((&parent.join(&gateway.client_ca), crl.as_deref())),
        )
        .map(Arc::new)
    };
    let mut tls = load_tls()?;
    let (signal, notify) = UnixStream::pair()?;
    signal_hook::low_level::pipe::register(signal_hook::consts::SIGTERM, notify.try_clone()?)?;
    signal_hook::low_level::pipe::register(signal_hook::consts::SIGINT, notify)?;
    let (mut reload, notify_reload) = UnixStream::pair()?;
    signal_hook::low_level::pipe::register(signal_hook::consts::SIGHUP, notify_reload)?;
    let listener = TcpListener::bind(gateway.bind)?;
    listener.set_nonblocking(true)?;
    crate::notify_ready()?;
    println!("READY {}", listener.local_addr()?);
    io::stdout().flush()?;

    let authority = Arc::new(authority);
    let admission = Arc::new(Admission::new(gateway.max_connections));
    let result = loop {
        let mut fds = [
            PollFd::new(&signal, PollFlags::IN),
            PollFd::new(&reload, PollFlags::IN),
            PollFd::new(&listener, PollFlags::IN),
        ];
        match poll(&mut fds, None) {
            Ok(_) => {}
            Err(rustix::io::Errno::INTR) => continue,
            Err(error) => break Err(error.into()),
        }
        if !fds[0].revents().is_empty() {
            break Ok(());
        }
        let accept = !fds[2].revents().is_empty();
        if !fds[1].revents().is_empty() {
            match reload.read(&mut [0; 256]) {
                Ok(0) => break Err(io::Error::from(io::ErrorKind::UnexpectedEof).into()),
                Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
                Err(error) => break Err(error.into()),
                Ok(_) => {}
            }
            match load_tls() {
                Ok(updated) => {
                    tls = updated;
                    eprintln!("emda-server key API TLS configuration reloaded");
                }
                Err(_) => eprintln!(
                    "emda-server key API TLS reload failed, keeping previous configuration"
                ),
            }
        }
        if !accept {
            continue;
        }
        match listener.accept() {
            Ok((socket, _)) => {
                let Some(permit) = admission.enter() else {
                    continue;
                };
                let authority = Arc::clone(&authority);
                let tls = Arc::clone(&tls);
                let deadline = Instant::now() + Duration::from_millis(gateway.timeout_ms);
                if let Err(error) = std::thread::Builder::new()
                    .name("emda-key-api".into())
                    .spawn(move || {
                        let _permit = permit;
                        let _ = serve_tls(&authority, tls, socket, deadline);
                    })
                {
                    eprintln!("emda-server could not start a key API handler: {error}");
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
            Err(error) => break Err(error.into()),
        }
    };
    drop(listener);
    while !admission.is_idle() {
        std::thread::sleep(Duration::from_millis(10));
    }
    result
}

fn serve_tls(
    authority: &Authority,
    tls: Arc<ServerConfig>,
    socket: TcpStream,
    deadline: Instant,
) -> io::Result<()> {
    socket.set_nonblocking(true)?;
    socket.set_nodelay(true)?;
    let mut connection = ServerConnection::new(tls).map_err(io::Error::other)?;
    connection.set_buffer_limit(Some(MAX_REQUEST));
    let mut stream = StreamOwned::new(connection, DeadlineSocket { socket, deadline });
    let body = response_body(authority, deadline, true, |buf| stream.read_exact(buf))?;
    stream.sock.deadline = Instant::now() + Duration::from_secs(1);
    finish_tls_reply(&mut stream, &[&(body.len() as u32).to_be_bytes(), &body])
}

fn write_frame(stream: &mut impl Write, body: &[u8]) -> io::Result<()> {
    stream.write_all(&(body.len() as u32).to_be_bytes())?;
    stream.write_all(body)?;
    stream.flush()
}

fn read_unix(stream: &mut UnixStream, mut buf: &mut [u8], deadline: Instant) -> io::Result<()> {
    while !buf.is_empty() {
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err(io::ErrorKind::TimedOut.into());
        }
        stream.set_read_timeout(Some(remaining))?;
        let n = stream.read(buf)?;
        if n == 0 {
            return Err(io::ErrorKind::UnexpectedEof.into());
        }
        buf = &mut buf[n..];
    }
    Ok(())
}

fn response_body(
    authority: &Authority,
    deadline: Instant,
    allow_federation: bool,
    mut read: impl FnMut(&mut [u8]) -> io::Result<()>,
) -> io::Result<Vec<u8>> {
    let mut header = [0; 4];
    read(&mut header)?;
    let len = u32::from_be_bytes(header) as usize;
    let request = if (1..=MAX_REQUEST).contains(&len) {
        let mut body = vec![0; len];
        read(&mut body)?;
        serde_json::from_slice(&body).ok()
    } else {
        None
    };
    let response = match request {
        Some(request) => match execute(
            &authority.config,
            &authority.identities,
            &authority.policy,
            request,
            deadline,
            allow_federation,
        ) {
            Ok(value) => json!({"ok":true,"result":value}),
            Err(code) => json!({"ok":false,"error":code}),
        },
        None => json!({"ok":false,"error":"invalid_request"}),
    };
    let body = serde_json::to_vec(&response)?;
    if body.len() > crate::MAX_CONFIG_BYTES as usize {
        return Ok(br#"{"ok":false,"error":"limit"}"#.to_vec());
    }
    Ok(body)
}

fn execute(
    config: &Config,
    identities: &Path,
    policy: &Path,
    request: Request,
    deadline: Instant,
    allow_federation: bool,
) -> Result<Value, &'static str> {
    if Instant::now() >= deadline {
        return Err("timeout");
    }
    // Check the current identity snapshot on each request, including revocations.
    let accounts = read_accounts(config, identities).map_err(|_| "unavailable")?;
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| "unavailable")?
        .as_secs();
    let (grant, expires, local_digest) = if let Some(id) = &request.account {
        let token = decode_secret(&request.token).ok_or("unauthorized")?;
        let actual: [u8; 32] = Sha256::digest(token).into();
        let account = accounts
            .accounts
            .iter()
            .find(|a| &a.id == id)
            .ok_or("unauthorized")?;
        let expected = decode_secret(&account.token_sha256).ok_or("unauthorized")?;
        if !bool::from(expected.ct_eq(&actual)) || now >= account.expires_unix_seconds {
            return Err("unauthorized");
        }
        (
            *account.projects.get(&request.project).ok_or("forbidden")?,
            account.expires_unix_seconds,
            Some(account.token_sha256.as_str()),
        )
    } else {
        let federation = accounts
            .federation
            .as_ref()
            .filter(|_| allow_federation)
            .ok_or("unauthorized")?;
        let (grant, expires) = federation.authorize(&request.token, &request.project, now)?;
        (grant, expires, None)
    };
    if Instant::now() >= deadline {
        return Err("timeout");
    }
    let mut state = keys::Policy::try_open(config, policy).map_err(|_| "unavailable")?;
    if local_digest.is_some_and(|digest| state.contains_digest(digest)) {
        return Err("unauthorized");
    }
    let credentials = state.project(&request.project).map_err(|_| "unavailable")?;
    let result = match request.operation {
        Action::List => {
            let listed: Vec<_> = credentials.iter().map(|key| {
                json!({"id":key.id,"role":key.role,"scope":key.scope,"expires_unix_seconds":key.expires_unix_seconds})
            }).collect();
            return Ok(json!(listed));
        }
        Action::Issue {
            id,
            role,
            expires_unix_seconds,
            scope,
        } => {
            if !grant.allows(role) {
                return Err("forbidden");
            }
            validate_id(&id).map_err(|_| "invalid_request")?;
            if expires_unix_seconds <= now || expires_unix_seconds > expires {
                return Err("invalid_request");
            }
            if let Some(scope) = &scope {
                scope.validate().map_err(|_| "invalid_request")?;
            }
            if credentials.len() >= 64 {
                return Err("limit");
            }
            if credentials.iter().any(|key| key.id == id) {
                return Err("already_exists");
            }
            let (token, digest) = keys::generate_token().map_err(|_| "unavailable")?;
            credentials.push(CredentialConfig {
                id,
                role,
                expires_unix_seconds,
                scope,
                token_sha256: digest,
            });
            json!({"token":token})
        }
        Action::Rotate {
            id,
            expires_unix_seconds,
        } => {
            let key = credentials
                .iter_mut()
                .find(|key| key.id == id)
                .ok_or("not_found")?;
            if !grant.allows(key.role) {
                return Err("forbidden");
            }
            if expires_unix_seconds <= now || expires_unix_seconds > expires {
                return Err("invalid_request");
            }
            let (token, digest) = keys::generate_token().map_err(|_| "unavailable")?;
            key.token_sha256 = digest;
            key.expires_unix_seconds = expires_unix_seconds;
            json!({"token":token})
        }
        Action::Revoke { id } => {
            let index = credentials
                .iter()
                .position(|key| key.id == id)
                .ok_or("not_found")?;
            if !grant.allows(credentials[index].role) {
                return Err("forbidden");
            }
            credentials.remove(index);
            Value::Null
        }
    };
    if Instant::now() >= deadline {
        return Err("timeout");
    }
    state.commit().map_err(|_| "outcome_unknown")?;
    Ok(result)
}
