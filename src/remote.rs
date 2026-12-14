//! Rust client for the standalone EMDA-DB TLS service.

use crate::{CollectionSchema, SqlValue};
use rustls::crypto::aws_lc_rs;
use rustls::pki_types::{CertificateDer, ServerName, pem::PemObject};
use rustls::{ClientConfig, ClientConnection, RootCertStore, StreamOwned};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::collections::HashSet;
use std::fmt;
use std::io::{self, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::Path;
use std::sync::Arc;
use std::time::{Duration, Instant};

mod partitioned;
mod server_crl;
use server_crl::ServerCrl;
mod trust_window;
mod wire_hex;
pub use partitioned::{PartitionReadLimits, PartitionedProject, document_partition_index};

/// Version of the standalone request protocol.
pub const PROTOCOL_VERSION: u16 = 1;
/// Largest allowed serialized request or response body in bytes.
pub const MAX_FRAME_BYTES: usize = 256 * 1024;
/// TLS ALPN identifier for sequential requests on a standalone connection.
pub const SESSION_ALPN: &[u8] = b"emda-session-v1";
/// Maximum number of exchanges over one negotiated connection.
pub const MAX_SESSION_REQUESTS: usize = 8192;

/// One key and its canonical lowercase hex value in a `kv_put_many` request.
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct KvPutEntry {
    pub key: String,
    pub value_hex: String,
}

/// An authenticated operation sent to an EMDA-DB server.
#[derive(Serialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum Operation<'a> {
    /// Validate this credential without requesting data or the admin status.
    ProjectPing,
    ProjectStatus,
    /// Acquire and release a store lease without reading or changing user data.
    ProjectWake,
    ProjectUsage,
    /// Page through a readable KV prefix on an unsharded project.
    /// Pass the previous response's `next_after` as the exclusive cursor.
    KvKeys {
        prefix: &'a str,
        after: Option<&'a str>,
        limit: usize,
    },
    KvGet {
        key: &'a str,
    },
    KvPut {
        key: &'a str,
        value_hex: String,
    },
    KvDelete {
        key: &'a str,
    },
    /// Require the previous SHA-256 in hex, or "missing" for insert only.
    KvComparePut {
        key: &'a str,
        expected_sha256: &'a str,
        value_hex: String,
    },
    /// Require the SHA-256 of an existing value before deleting it.
    KvCompareDelete {
        key: &'a str,
        expected_sha256: &'a str,
    },
    DocumentCreate {
        collection: &'a str,
        schema: &'a CollectionSchema,
    },
    DocumentGet {
        collection: &'a str,
        id: &'a str,
    },
    DocumentInsert {
        collection: &'a str,
        id: &'a str,
        document: &'a Value,
    },
    DocumentReplace {
        collection: &'a str,
        id: &'a str,
        document: &'a Value,
    },
    DocumentDelete {
        collection: &'a str,
        id: &'a str,
    },
    Sql {
        statement: &'a str,
        params: Vec<Value>,
    },
    SqlRead {
        statement: &'a str,
        params: Vec<Value>,
    },
}

impl<'a> Operation<'a> {
    /// Constructs a write operation for an arbitrary binary value.
    pub fn kv_put(key: &'a str, value: &[u8]) -> Result<Self, Error> {
        if value.len() > MAX_FRAME_BYTES / 2 {
            return Err(Error::Limit);
        }
        Ok(Self::KvPut {
            key,
            value_hex: to_hex(value),
        })
    }

    /// Encodes the engine's typed SQL arguments as JSON scalars.
    pub fn sql(statement: &'a str, params: &[SqlValue]) -> Result<Self, Error> {
        Ok(Self::Sql {
            statement,
            params: Self::sql_args(statement, params)?,
        })
    }

    /// Requests SQL with server-enforced read-only semantics.
    pub fn sql_read(statement: &'a str, params: &[SqlValue]) -> Result<Self, Error> {
        Ok(Self::SqlRead {
            statement,
            params: Self::sql_args(statement, params)?,
        })
    }

    fn sql_args(statement: &str, params: &[SqlValue]) -> Result<Vec<Value>, Error> {
        // The service checks tighter SQL bounds after authentication.
        if params.len() > 256 {
            return Err(Error::Limit);
        }
        let mut bytes = statement.len();
        let mut cells = Vec::with_capacity(params.len());
        for value in params {
            bytes = bytes.saturating_add(match value {
                SqlValue::Text(text) => text.len(),
                _ => 1,
            });
            if bytes > MAX_FRAME_BYTES {
                return Err(Error::Limit);
            }
            let cell = match value {
                SqlValue::Null => Value::Null,
                SqlValue::Integer(value) => (*value).into(),
                SqlValue::Real(value) if value.is_finite() => (*value).into(),
                SqlValue::Real(_) => {
                    return Err(Error::InvalidInput("non-finite SQL parameter"));
                }
                SqlValue::Boolean(value) => (*value).into(),
                SqlValue::Text(text) => text.clone().into(),
            };
            cells.push(cell);
        }
        Ok(cells)
    }
}

/// Connection and authentication settings. The token is an unlogged secret.
pub struct ClientOptions {
    pub address: SocketAddr,
    pub server_name: String,
    pub project: String,
    pub credential: String,
    pub token: String,
    pub timeout: Duration,
}

/// A reusable client configuration. Requests open individual TLS connections
/// unless sent through an explicitly opened session.
pub struct Client {
    options: ClientOptions,
    server_name: ServerName<'static>,
    tls: Arc<ClientConfig>,
}

/// A negotiated standalone TLS connection for sequential requests.
pub struct Session<'a> {
    client: &'a Client,
    stream: Option<StreamOwned<ClientConnection, DeadlineSocket>>,
    remaining: usize,
}

/// Failure to issue a request or obtain its response.
#[derive(Debug)]
pub enum Error {
    InvalidInput(&'static str),
    Limit,
    /// The client failed before transmitting any application request.
    Connect(io::Error),
    /// Transmission started and a response could not be verified.
    /// Reconcile mutations before attempting them again.
    ResponseUnknown(io::Error),
    /// An authenticated server error code, including `outcome_unknown`.
    Server(String),
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidInput(message) => f.write_str(message),
            Self::Limit => f.write_str("request exceeds the frame limit"),
            Self::Connect(error) => write!(f, "could not connect to EMDA-DB: {error}"),
            Self::ResponseUnknown(error) => write!(f, "EMDA-DB response unavailable: {error}"),
            Self::Server(code) => write!(f, "EMDA-DB returned {code}"),
        }
    }
}
impl std::error::Error for Error {}

impl Client {
    /// Requires the same hybrid key agreement and cipher as the default server.
    /// Prebuilt roots lack validity dates. Use [`Self::with_ca_pem`] for date enforcement.
    pub fn new(options: ClientOptions, roots: RootCertStore) -> Result<Self, Error> {
        Self::configure(options, roots, None, None)
    }

    /// Check the server leaf against one complete DER-encoded issuer CRL.
    /// Prebuilt roots lack validity dates. Use [`Self::with_ca_pem_and_server_crl`]
    /// to enforce both checks.
    /// Unknown status and expired lists fail the handshake. Supply a fresh
    /// list and rebuild the client on rotation. Existing sessions must be
    /// closed separately. Intermediate certificates are not checked for revocation.
    pub fn with_server_crl(
        options: ClientOptions,
        roots: RootCertStore,
        crl_der: Vec<u8>,
    ) -> Result<Self, Error> {
        Self::configure(options, roots, Some(ServerCrl::Leaf(crl_der)), None)
    }

    fn configure(
        options: ClientOptions,
        roots: RootCertStore,
        crl: Option<ServerCrl>,
        window: Option<trust_window::TrustWindow>,
    ) -> Result<Self, Error> {
        let server_name = ServerName::try_from(options.server_name.clone())
            .map_err(|_| Error::InvalidInput("invalid server DNS name or IP"))?;
        if options.timeout.is_zero() || options.timeout > Duration::from_secs(60) {
            return Err(Error::InvalidInput(
                "timeout must be at most 60 seconds and positive",
            ));
        }
        let valid_name = |value: &str| {
            (1..=48).contains(&value.len())
                && value
                    .bytes()
                    .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'-')
        };
        if !valid_name(&options.project) || !valid_name(&options.credential) {
            return Err(Error::InvalidInput(
                "invalid project or credential identifier",
            ));
        }
        if options.token.len() != 64
            || !options
                .token
                .bytes()
                .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
        {
            return Err(Error::InvalidInput("token must be 64 lowercase hex digits"));
        }
        let mut provider = aws_lc_rs::default_provider();
        provider.kx_groups = vec![aws_lc_rs::kx_group::X25519MLKEM768];
        provider.cipher_suites = vec![aws_lc_rs::cipher_suite::TLS13_AES_256_GCM_SHA384];
        let provider = Arc::new(provider);
        let builder = ClientConfig::builder_with_provider(Arc::clone(&provider))
            .with_protocol_versions(&[&rustls::version::TLS13])
            .map_err(|error| Error::Connect(io::Error::other(error)))?;
        let mut tls = if let Some(policy) = crl {
            let verifier = policy
                .verifier(rustls::client::WebPkiServerVerifier::builder_with_provider(
                    Arc::new(roots),
                    provider,
                ))
                .map_err(Error::InvalidInput)?;
            let mut tls = builder.with_webpki_verifier(verifier).with_no_client_auth();
            tls.resumption = rustls::client::Resumption::disabled();
            tls
        } else {
            builder.with_root_certificates(roots).with_no_client_auth()
        };
        if let Some(window) = window {
            tls.time_provider = Arc::new(window);
            tls.resumption = rustls::client::Resumption::disabled();
        }
        Ok(Self {
            options,
            server_name,
            tls: Arc::new(tls),
        })
    }

    /// Require every certificate in this PEM trust bundle to be current
    /// at load and on each new TLS handshake. Rotate before the earliest expiry.
    pub fn with_ca_pem(options: ClientOptions, path: impl AsRef<Path>) -> Result<Self, Error> {
        Self::configure_pem(options, path.as_ref(), None)
    }

    /// Combine the PEM date policy of [`Self::with_ca_pem`] with the server
    /// leaf revocation checks of [`Self::with_server_crl`].
    pub fn with_ca_pem_and_server_crl(
        options: ClientOptions,
        path: impl AsRef<Path>,
        crl_der: Vec<u8>,
    ) -> Result<Self, Error> {
        Self::configure_pem(options, path.as_ref(), Some(ServerCrl::Leaf(crl_der)))
    }

    /// Check trust dates and revocation along a root → intermediate → server path.
    /// Supply a PEM root bundle and two full DER CRLs (at most 1 MiB each):
    /// the intermediate's list for server leaves and the root's list for the
    /// intermediate. Use distinct issuer names. Each new connection checks
    /// every non-anchor certificate on the verified path. Unknown status and
    /// expired lists fail the handshake. Rebuild the client and close existing
    /// sessions when updating the lists or trust bundle.
    pub fn with_ca_pem_and_server_chain_crls(
        options: ClientOptions,
        path: impl AsRef<Path>,
        leaf_crl_der: Vec<u8>,
        issuer_crl_der: Vec<u8>,
    ) -> Result<Self, Error> {
        Self::configure_pem(
            options,
            path.as_ref(),
            Some(ServerCrl::Chain {
                leaf: leaf_crl_der,
                issuer: issuer_crl_der,
            }),
        )
    }

    fn configure_pem(
        options: ClientOptions,
        path: &Path,
        crl: Option<ServerCrl>,
    ) -> Result<Self, Error> {
        let certificates = CertificateDer::pem_file_iter(path)
            .map_err(|err| Error::Connect(io::Error::other(err)))?;
        let (roots, window) =
            trust_window::TrustWindow::load(certificates).map_err(Error::InvalidInput)?;
        Self::configure(options, roots, crl, Some(window))
    }

    /// Sends one operation, returning its JSON result. No failures are retried.
    pub fn request(&self, operation: &Operation<'_>) -> Result<Value, Error> {
        self.request_with_layout(operation, None)
    }

    /// Read 1–64 keys from one unsharded state, preserving order and duplicates.
    /// The aggregate value limit is 127 KiB, counting duplicates.
    pub fn kv_get_many(&self, keys: &[&str]) -> Result<Vec<Option<Vec<u8>>>, Error> {
        let op = many_operation(keys)?;
        let reply = self.request_until(&op, None, Instant::now() + self.options.timeout)?;
        decode_many(reply, keys.len())
    }

    /// Atomically write 1–64 distinct keys to one unsharded state. Keys are
    /// 1–1023 UTF-8 bytes and the whole encoded request must fit one frame.
    /// Never retried: reconcile after [`Error::ResponseUnknown`] or a server
    /// `outcome_unknown` before writing again.
    pub fn kv_put_many(&self, entries: &[(&str, &[u8])]) -> Result<(), Error> {
        let op = put_many_operation(entries)?;
        let reply = self.request_until(&op, None, Instant::now() + self.options.timeout)?;
        expect_null(reply)
    }

    /// Open a sequential session. Failure does not fall back to another
    /// protocol or send any application request.
    pub fn open_session(&self) -> Result<Session<'_>, Error> {
        let mut tls = self.tls.as_ref().clone();
        tls.alpn_protocols = vec![SESSION_ALPN.to_vec()];
        let deadline = Instant::now() + self.options.timeout;
        let stream = self.connect(Arc::new(tls), deadline, true)?;
        if stream.conn.alpn_protocol() != Some(SESSION_ALPN) {
            return Err(Error::Connect(io::Error::new(
                io::ErrorKind::Unsupported,
                "server did not negotiate an EMDA-DB session",
            )));
        }
        Ok(Session {
            client: self,
            stream: Some(stream),
            remaining: MAX_SESSION_REQUESTS,
        })
    }

    fn request_with_layout(
        &self,
        operation: &Operation<'_>,
        kv_layout: Option<&str>,
    ) -> Result<Value, Error> {
        self.request_until(operation, kv_layout, Instant::now() + self.options.timeout)
    }

    fn request_until(
        &self,
        operation: &impl Serialize,
        kv_layout: Option<&str>,
        deadline: Instant,
    ) -> Result<Value, Error> {
        let body = self.encode_request(operation, kv_layout)?;
        let mut stream = self.connect(Arc::clone(&self.tls), deadline, false)?;
        exchange(&mut stream, &body)
    }

    fn encode_request(
        &self,
        operation: &impl Serialize,
        kv_layout: Option<&str>,
    ) -> Result<Vec<u8>, Error> {
        #[derive(Serialize)]
        struct Request<'a, 'b, O> {
            version: u16,
            project: &'a str,
            credential: &'a str,
            token: &'a str,
            #[serde(skip_serializing_if = "Option::is_none")]
            kv_layout: Option<&'a str>,
            operation: &'b O,
        }
        let mut body = Frame(vec![0; 4]);
        serde_json::to_writer(
            &mut body,
            &Request {
                version: PROTOCOL_VERSION,
                project: &self.options.project,
                credential: &self.options.credential,
                token: &self.options.token,
                kv_layout,
                operation,
            },
        )
        .map_err(|_| Error::Limit)?;
        let length = (body.0.len() - 4) as u32;
        body.0[..4].copy_from_slice(&length.to_be_bytes());
        Ok(body.0)
    }

    fn connect(
        &self,
        tls: Arc<ClientConfig>,
        deadline: Instant,
        nodelay: bool,
    ) -> Result<StreamOwned<ClientConnection, DeadlineSocket>, Error> {
        let left = deadline
            .checked_duration_since(Instant::now())
            .filter(|left| !left.is_zero())
            .ok_or_else(|| {
                Error::Connect(io::Error::new(
                    io::ErrorKind::TimedOut,
                    "request deadline expired",
                ))
            })?;
        let socket =
            TcpStream::connect_timeout(&self.options.address, left).map_err(Error::Connect)?;
        if nodelay {
            socket.set_nodelay(true).map_err(Error::Connect)?;
        }
        let mut socket = DeadlineSocket { socket, deadline };
        let mut connection = ClientConnection::new(tls, self.server_name.clone())
            .map_err(|err| Error::Connect(io::Error::other(err)))?;
        connection.set_buffer_limit(Some(MAX_FRAME_BYTES));
        connection
            .complete_io(&mut socket)
            .map_err(Error::Connect)?;

        Ok(StreamOwned::new(connection, socket))
    }
}

impl Session<'_> {
    /// Send an authenticated request on the same connection. Transport
    /// failures, `invalid_request` and `unsupported_version` retire the
    /// session without retrying. The caller still gets the original error.
    pub fn request(&mut self, operation: &Operation<'_>) -> Result<Value, Error> {
        self.send(operation)
    }

    /// Like [Client::kv_get_many], using this session without a retry.
    pub fn kv_get_many(&mut self, keys: &[&str]) -> Result<Vec<Option<Vec<u8>>>, Error> {
        let reply = self.send(&many_operation(keys)?)?;
        decode_many(reply, keys.len()).inspect_err(|_| self.stream = None)
    }

    /// Like [Client::kv_put_many], using this session without a retry.
    pub fn kv_put_many(&mut self, entries: &[(&str, &[u8])]) -> Result<(), Error> {
        let reply = self.send(&put_many_operation(entries)?)?;
        expect_null(reply).inspect_err(|_| self.stream = None)
    }

    fn send(&mut self, operation: &impl Serialize) -> Result<Value, Error> {
        let stream = self.stream.as_mut().ok_or_else(|| {
            Error::Connect(io::Error::new(
                io::ErrorKind::NotConnected,
                "EMDA-DB session closed",
            ))
        })?;
        let deadline = Instant::now() + self.client.options.timeout;
        let body = self.client.encode_request(operation, None)?;
        stream.sock.deadline = deadline;
        let result = exchange(stream, &body);
        self.remaining -= 1;
        let protocol_refusal = matches!(&result, Err(Error::Server(code))
            if matches!(code.as_str(), "invalid_request" | "unsupported_version"));
        if self.remaining == 0
            || protocol_refusal
            || matches!(result, Err(Error::ResponseUnknown(_)))
        {
            self.stream = None;
        }
        result
    }
}

// Keep Operation exhaustive for existing remote-client consumers.
#[derive(Serialize)]
struct ManyOperation<'a> {
    op: &'static str,
    keys: &'a [&'a str],
}

fn many_operation<'a>(keys: &'a [&'a str]) -> Result<ManyOperation<'a>, Error> {
    if !(1..=64).contains(&keys.len()) || keys.iter().any(|k| !(1..=1023).contains(&k.len())) {
        return Err(Error::InvalidInput("invalid KV key list"));
    }
    Ok(ManyOperation {
        op: "kv_get_many",
        keys,
    })
}

#[derive(Serialize)]
struct PutManyOperation<'a> {
    op: &'static str,
    #[serde(serialize_with = "serialize_put_entries")]
    entries: &'a [(&'a str, &'a [u8])],
}

// Borrow keys and reuse one buffer for the longest value. Serde consumes
// each entry before we overwrite the scratch bytes for the next one.
fn serialize_put_entries<S: serde::Serializer>(
    entries: &[(&str, &[u8])],
    serializer: S,
) -> Result<S::Ok, S::Error> {
    use serde::ser::SerializeSeq;
    #[derive(Serialize)]
    struct Entry<'a> {
        key: &'a str,
        value_hex: &'a str,
    }
    let mut seq = serializer.serialize_seq(Some(entries.len()))?;
    let mut scratch = vec![0; entries.iter().map(|(_, v)| v.len()).max().unwrap_or(0) * 2];
    for &(key, value) in entries {
        let out = &mut scratch[..2 * value.len()];
        wire_hex::encode_hex(value, out);
        let value_hex = std::str::from_utf8(out).expect("ASCII hex digits");
        seq.serialize_element(&Entry { key, value_hex })?;
    }
    seq.end()
}

fn put_many_operation<'a>(
    entries: &'a [(&'a str, &'a [u8])],
) -> Result<PutManyOperation<'a>, Error> {
    let mut seen = HashSet::new();
    if !(1..=64).contains(&entries.len())
        || !entries
            .iter()
            .all(|(key, _)| (1..=1023).contains(&key.len()) && seen.insert(*key))
    {
        return Err(Error::InvalidInput("invalid KV entry list"));
    }
    // Refuse values that cannot fit before encoding any of them. The frame
    // writer then checks the exact size, including JSON escapes in the keys.
    entries
        .iter()
        .try_fold(MAX_FRAME_BYTES / 2, |left, (_, value)| {
            left.checked_sub(value.len())
        })
        .ok_or(Error::Limit)?;
    Ok(PutManyOperation {
        op: "kv_put_many",
        entries,
    })
}

fn to_hex(value: &[u8]) -> String {
    let mut out = vec![0; value.len() * 2];
    wire_hex::encode_hex(value, &mut out);
    String::from_utf8(out).expect("ASCII hex digits")
}

// Any other acknowledgment leaves the outcome of the write unverified.
fn expect_null(reply: Value) -> Result<(), Error> {
    if reply.is_null() {
        Ok(())
    } else {
        Err(Error::ResponseUnknown(io::ErrorKind::InvalidData.into()))
    }
}

fn decode_many(reply: Value, count: usize) -> Result<Vec<Option<Vec<u8>>>, Error> {
    let invalid = || Error::ResponseUnknown(io::ErrorKind::InvalidData.into());
    let values = reply
        .as_array()
        .filter(|v| v.len() == count)
        .ok_or_else(invalid)?;
    let mut budget = 127 * 1024_usize;
    values
        .iter()
        .map(|v| {
            if v.is_null() {
                return Ok(None);
            }
            let hex = v.as_str().ok_or_else(invalid)?;
            budget = budget.checked_sub(hex.len() / 2).ok_or_else(invalid)?;
            wire_hex::from_hex(hex).map(Some).ok_or_else(invalid)
        })
        .collect()
}

fn exchange(stream: &mut (impl Read + Write), body: &[u8]) -> Result<Value, Error> {
    stream.write_all(body).map_err(Error::ResponseUnknown)?;
    stream.flush().map_err(Error::ResponseUnknown)?;
    read_response(stream)
}

/// Routes KV operations to one client in immutable shard-index order.
pub struct ShardedKv {
    layout: String,
    shards: Vec<Client>,
}

impl ShardedKv {
    /// Creates a route for an already provisioned layout.
    pub fn new(layout: String, shards: Vec<Client>) -> Result<Self, Error> {
        if !(1..=48).contains(&layout.len())
            || !layout
                .bytes()
                .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'-')
            || !(2..=256).contains(&shards.len())
        {
            return Err(Error::InvalidInput("invalid KV shard layout"));
        }
        Ok(Self { layout, shards })
    }

    /// Executes a KV operation on its owning shard. Returns the normal protocol result.
    pub fn request(&self, operation: &Operation<'_>) -> Result<Value, Error> {
        let key = match operation {
            Operation::KvGet { key }
            | Operation::KvPut { key, .. }
            | Operation::KvDelete { key } => key,
            _ => {
                return Err(Error::InvalidInput(
                    "shard route requires a point KV operation",
                ));
            }
        };
        let index = kv_shard_index(key, self.shards.len() as u16)
            .ok_or(Error::InvalidInput("invalid KV key length"))?;
        self.shards[usize::from(index)].request_with_layout(operation, Some(&self.layout))
    }
}

/// Computes the zero-based owner of a valid UTF-8 key in a fixed KV layout.
pub fn kv_shard_index(key: &str, count: u16) -> Option<u16> {
    if !(1..=1023).contains(&key.len()) || !(2..=256).contains(&count) {
        return None;
    }
    let hash = Sha256::digest(key.as_bytes());
    let prefix = u64::from_be_bytes(hash[..8].try_into().expect("SHA-256 prefix"));
    Some((prefix % u64::from(count)) as u16)
}

fn read_response(stream: &mut impl Read) -> Result<Value, Error> {
    let mut size = [0_u8; 4];
    stream
        .read_exact(&mut size)
        .map_err(Error::ResponseUnknown)?;
    let len = u32::from_be_bytes(size) as usize;
    let invalid = || {
        Error::ResponseUnknown(io::Error::new(
            io::ErrorKind::InvalidData,
            "invalid response frame",
        ))
    };
    if !(1..=MAX_FRAME_BYTES).contains(&len) {
        return Err(invalid());
    }
    let mut body = vec![0; len];
    stream
        .read_exact(&mut body)
        .map_err(Error::ResponseUnknown)?;
    let object: Value =
        serde_json::from_slice(&body).map_err(|error| Error::ResponseUnknown(error.into()))?;
    let Value::Object(mut object) = object else {
        return Err(invalid());
    };
    match object.remove("ok") {
        Some(Value::Bool(true)) => object.remove("result").ok_or_else(invalid),
        Some(Value::Bool(false)) => match object.remove("error") {
            Some(Value::String(code))
                if (1..=48).contains(&code.len())
                    && code
                        .bytes()
                        .all(|byte| byte.is_ascii_lowercase() || byte == b'_') =>
            {
                Err(Error::Server(code))
            }
            _ => Err(invalid()),
        },
        _ => Err(invalid()),
    }
}

struct Frame(Vec<u8>);

impl Write for Frame {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        if bytes.len() > (MAX_FRAME_BYTES + 4).saturating_sub(self.0.len()) {
            return Err(io::Error::other("request exceeds frame limit"));
        }
        self.0.extend_from_slice(bytes);
        Ok(bytes.len())
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

struct DeadlineSocket {
    socket: TcpStream,
    deadline: Instant,
}

impl DeadlineSocket {
    fn remaining(&self) -> io::Result<Duration> {
        let remaining = self.deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err(io::Error::new(
                io::ErrorKind::TimedOut,
                "connection deadline exceeded",
            ));
        }
        Ok(remaining)
    }
}

impl Read for DeadlineSocket {
    fn read(&mut self, bytes: &mut [u8]) -> io::Result<usize> {
        self.socket.set_read_timeout(Some(self.remaining()?))?;
        self.socket.read(bytes)
    }
}

impl Write for DeadlineSocket {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        self.socket.set_write_timeout(Some(self.remaining()?))?;
        self.socket.write(bytes)
    }

    fn flush(&mut self) -> io::Result<()> {
        self.socket.flush()
    }
}

#[cfg(test)]
mod batch_tests;
