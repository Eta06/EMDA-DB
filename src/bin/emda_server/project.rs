use super::protocol::{self, Failure, Operation, ProjectReply, Request};
use database_engine::kv_shard::{self, KvShard};
use database_engine::sql::{
    IsolatedSqlReader, ScopedSqlQuery, SqlQueryAccess, SqlStatementKind, SqlStore,
};
use database_engine::{
    BatchOperation, CheckpointStore, DEFAULT_CHECKPOINT_BLOCK_CACHE_BYTES, DeltaMaintenanceWorker,
    DocumentDatabase, DocumentTransaction, DocumentTransactionMode, MutationFailure, SqlDatabase,
    SqlError, SqlLimits, SqlStatement, Store, StoreRecoveryLimits, TransactionFailure,
    is_transaction_conflict,
};
use parking_lot::{Condvar, Mutex, RwLock};
use serde::{Deserialize, Serialize};

#[path = "key_api.rs"]
pub mod key_api;

#[cfg(test)]
mod economy_document_tests;
#[path = "keys.rs"]
pub mod keys;
mod rebuild_economy;
mod request_cpu;
mod usage;
pub(crate) use rebuild_economy::{rebuild_economy_data, verify_plain_log};

/// Only one economy reclaim runs per process, so tests that make the request
/// take turns.
#[cfg(test)]
static RECLAIM_SERIAL: Mutex<()> = Mutex::new(());

use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet, VecDeque};
use std::fs::{self, DirBuilder};
use std::io;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use subtle::ConstantTimeEq;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub bind: std::net::SocketAddr,
    pub data_root: PathBuf,
    pub tls_cert: PathBuf,
    pub tls_key: PathBuf,
    #[serde(default = "require_hybrid_kex_by_default")]
    pub require_hybrid_kex: bool,
    pub max_connections: usize,
    pub timeout_ms: u64,
    pub credentials_file: Option<PathBuf>,
    pub credentials_poll_ms: Option<u64>,
    #[serde(default = "default_concurrent_wakes")]
    max_concurrent_wakes: usize,
    #[serde(default)]
    max_queued_wakes: usize,
    max_total_wake_weight: Option<usize>,
    pub projects: Vec<ProjectConfig>,
}

fn default_concurrent_wakes() -> usize {
    2
}

fn default_wake_weight() -> usize {
    1
}

fn require_hybrid_kex_by_default() -> bool {
    true
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ProjectConfig {
    id: String,
    max_in_flight: usize,
    request_rate: Option<RequestRate>,
    #[serde(default)]
    measure_request_cpu: bool,
    idle_timeout_ms: Option<u64>,
    #[serde(default = "default_wake_weight")]
    wake_weight: usize,
    data_log_bytes: u64,
    sql_log_bytes: u64,
    max_volume_bytes: Option<u64>,
    luks2_volume_uuid: Option<String>,
    store_key_file: Option<PathBuf>,
    #[cfg(feature = "packed-sql")]
    packed_sql: Option<PackedSqlConfig>,
    max_live_keys_per_store: usize,
    /// Ordinary stores only. Counts encoded keys independently for data and SQL.
    max_live_key_bytes_per_store: Option<usize>,
    kv_shard: Option<KvShard>,
    /// Economy (free tier) data: a delta-mode store whose log and other
    /// files share this byte quota. Documents require explicit opt-in. The SQL
    /// store is never opened. An empty data directory is prepared on first
    /// open. Setting this turns on the economy defaults below.
    economy_data_bytes: Option<u64>,
    /// Optional lower checkpoint block cache limit. Zero disables caching.
    economy_block_cache_bytes: Option<usize>,
    /// Economy only (default on): independent KV writes share one append
    /// and synchronization (each acknowledged only after it).
    economy_group_commit: Option<bool>,
    /// Allow collection-scoped document operations in this economy store.
    economy_documents: Option<bool>,
    /// Serve SQL from a reserved namespace in the same economy log.
    economy_sql: Option<bool>,
    /// Combined SQL and transaction queue budget on SQL-enabled economy projects.
    economy_admission_wait_ms: Option<u64>,
    /// Economy only: reclaim by an admin request is always allowed; this is
    /// the most temporary extra quota an operator may grant it (default 0).
    economy_reclaim_max_grant_bytes: Option<u64>,
    /// Opt-in wait for an active reclaim, never beyond the request deadline.
    economy_reclaim_wait_ms: Option<u64>,
    /// Economy only (default on): keeps room in the quota for the next
    /// reclaim, refusing writes early so a reclaim always fits.
    economy_reclaim_reserve: Option<bool>,
    /// Economy only, experimental (default off): folds and reclaims store
    /// values of up to 64 bytes inline in the base checkpoint (`EMDAIDX2`),
    /// so point reads of them need no log read. Needs the reclaim reserve.
    economy_inline_values: Option<bool>,
    /// Experimental read grouping for inline projects with the cache disabled.
    economy_point_reads: Option<bool>,
    #[serde(default)]
    credentials: Vec<CredentialConfig>,
}

#[cfg(feature = "packed-sql")]
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct PackedSqlConfig {
    table: String,
    key_file: PathBuf,
}

#[cfg(feature = "packed-sql")]
struct PackedSql {
    table: String,
    key: zeroize::Zeroizing<[u8; 32]>,
    worker: Arc<std::sync::OnceLock<std::thread::Thread>>,
}

#[cfg(feature = "packed-sql")]
const PACKED_SQL_FILE: &str = "packed.scan";

#[derive(Clone, Copy, Deserialize)]
#[serde(deny_unknown_fields)]
struct RequestRate {
    requests_per_second: u32,
    burst: u32,
}

impl RequestRate {
    fn valid(self) -> bool {
        (1..=100_000).contains(&self.requests_per_second) && (1..=100_000).contains(&self.burst)
    }
}

struct RateLimiter {
    policy: RequestRate,
    balance: Mutex<RateBalance>,
}

struct RateBalance {
    credit: u128,
    updated: Instant,
}

impl RateLimiter {
    // A request costs one billion credit units. Each elapsed nanosecond
    // refills requests_per_second units, preserving fractional credit.
    const REQUEST: u128 = 1_000_000_000;

    fn new(policy: RequestRate, now: Instant) -> Self {
        Self {
            policy,
            balance: Mutex::new(RateBalance {
                credit: u128::from(policy.burst) * Self::REQUEST,
                updated: now,
            }),
        }
    }

    fn admit(&self, now: Instant) -> bool {
        let mut balance = self.balance.lock();
        // Callers can arrive at this lock out of order. The clock never
        // moves backwards when a caller sampled its timestamp earlier.
        let now = now.max(balance.updated);
        let refill = (now - balance.updated)
            .as_nanos()
            .saturating_mul(u128::from(self.policy.requests_per_second));
        balance.credit = balance
            .credit
            .saturating_add(refill)
            .min(u128::from(self.policy.burst) * Self::REQUEST);
        balance.updated = now;
        if balance.credit < Self::REQUEST {
            return false;
        }
        balance.credit -= Self::REQUEST;
        true
    }
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct CredentialConfig {
    id: String,
    token_sha256: String,
    expires_unix_seconds: u64,
    role: Role,
    #[serde(
        default,
        deserialize_with = "deserialize_scope",
        skip_serializing_if = "Option::is_none"
    )]
    scope: Option<CredentialScope>,
}

fn deserialize_scope<'de, D>(deserializer: D) -> Result<Option<CredentialScope>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    CredentialScope::deserialize(deserializer).map(Some)
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct CredentialScope {
    #[serde(default)]
    kv_prefixes: HashMap<String, DatasetAccess>,
    #[serde(default)]
    document_collections: HashMap<String, DatasetAccess>,
    #[serde(default)]
    sql_tables: HashMap<String, DatasetAccess>,
    #[serde(default, skip_serializing_if = "HashMap::is_empty")]
    sql_row_filters: HashMap<String, SqlRowFilter>,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct SqlRowFilter {
    column: String,
    equals: String,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    allow_writes: bool,
}

impl CredentialScope {
    fn validate(&self) -> io::Result<()> {
        if self.kv_prefixes.len() > 64
            || self.document_collections.len() > 64
            || self.sql_tables.len() > 64
            || self
                .kv_prefixes
                .keys()
                .any(|prefix| !(1..=1023).contains(&prefix.len()))
            || self
                .document_collections
                .keys()
                .any(|name| !(1..=128).contains(&name.len()))
            || self.sql_tables.keys().any(|name| {
                !(1..=database_engine::sql::MAX_SQL_IDENTIFIER_BYTES).contains(&name.len())
            })
            || self.sql_row_filters.len() > 64
            || self.sql_row_filters.iter().any(|(table, filter)| {
                !Self::permits(
                    self.sql_tables.get(table),
                    if filter.allow_writes {
                        Role::Write
                    } else {
                        Role::Read
                    },
                ) || !(1..=database_engine::sql::MAX_SQL_IDENTIFIER_BYTES)
                    .contains(&filter.column.len())
                    || filter.equals.len() > 4096
            })
        {
            return Err(config_error("invalid credential scope"));
        }
        Ok(())
    }

    fn kv_access(&self, key: &str) -> Option<&DatasetAccess> {
        self.kv_prefixes
            .iter()
            .filter(|(prefix, _)| key.starts_with(prefix.as_str()))
            .max_by_key(|(prefix, _)| prefix.len())
            .map(|(_, access)| access)
    }

    fn allows(&self, operation: &Operation, required: Role) -> bool {
        let access = match operation {
            // A whole prefix must be readable. Even one write-only child
            // would expose names through the page or the continuation key.
            Operation::KvKeys { prefix, .. } => {
                if self.kv_prefixes.iter().any(|(child, access)| {
                    child.starts_with(prefix.as_str()) && !Self::permits(Some(access), Role::Read)
                }) {
                    return false;
                }
                self.kv_prefixes
                    .iter()
                    .filter(|(scope, _)| prefix.starts_with(scope.as_str()))
                    .max_by_key(|(scope, _)| scope.len())
                    .map(|(_, access)| access)
            }
            Operation::KvPutMany { entries } => {
                return entries
                    .iter()
                    .all(|entry| Self::permits(self.kv_access(&entry.key), Role::Write));
            }
            Operation::KvGetMany { keys } => {
                return keys
                    .iter()
                    .all(|key| Self::permits(self.kv_access(key), Role::Read));
            }
            Operation::KvGet { key }
            | Operation::KvPut { key, .. }
            | Operation::KvComparePut { key, .. }
            | Operation::KvCompareDelete { key, .. }
            | Operation::KvDelete { key } => self.kv_access(key),
            Operation::DocumentGet { collection, .. }
            | Operation::DocumentInsert { collection, .. }
            | Operation::DocumentReplace { collection, .. }
            | Operation::DocumentDelete { collection, .. } => {
                self.document_collections.get(collection)
            }
            Operation::DocumentCreate { .. }
            | Operation::Sql { .. }
            | Operation::SqlRead { .. }
            | Operation::ProjectPing
            | Operation::ProjectWake
            | Operation::ProjectStatus
            | Operation::ProjectUsage
            | Operation::EconomyReclaim { .. } => None,
        };
        // A conditional mutation compares stored bytes, so even a refusal
        // carries information beyond ordinary write-only access.
        if matches!(
            operation,
            Operation::KvComparePut { .. } | Operation::KvCompareDelete { .. }
        ) {
            return Self::permits(access, Role::Read) && Self::permits(access, Role::Write);
        }
        Self::permits(access, required)
    }

    fn permits(access: Option<&DatasetAccess>, required: Role) -> bool {
        match access {
            Some(DatasetAccess::Read) => required == Role::Read,
            Some(DatasetAccess::Write) => required <= Role::Write,
            Some(DatasetAccess::WriteOnly) => required == Role::Write,
            None => false,
        }
    }

    fn query_access(&self, table: &str) -> SqlQueryAccess<'_> {
        if !Self::permits(self.sql_tables.get(table), Role::Read) {
            return SqlQueryAccess::Denied;
        }
        match self.sql_row_filters.get(table) {
            Some(filter) => SqlQueryAccess::TextEquals {
                column: &filter.column,
                value: &filter.equals,
            },
            None => SqlQueryAccess::AllRows,
        }
    }
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum DatasetAccess {
    Read,
    Write,
    WriteOnly,
}

#[derive(Clone, Copy, Deserialize, PartialEq, Eq, PartialOrd, Ord, Serialize)]
#[serde(rename_all = "snake_case")]
enum Role {
    Read,
    Write,
    Admin,
}

pub(crate) struct Credential {
    digest: [u8; 32],
    expires_unix_seconds: u64,
    role: Role,
    scope: Option<CredentialScope>,
}

enum SqlGrant<'stmt, 'scope> {
    Unscoped,
    Query(ScopedSqlQuery<'stmt, 'scope>),
    Mutation(&'stmt str, Option<&'scope SqlRowFilter>),
}

impl Credential {
    pub(crate) fn authorize_route(
        &self,
        operation: &Operation,
        group: bool,
    ) -> Result<(), Failure> {
        if group
            && !matches!(
                operation,
                Operation::KvGet { .. } | Operation::KvPut { .. } | Operation::KvDelete { .. }
            )
        {
            return Err(Failure::InvalidOperation);
        }
        self.authorize_admin(operation)?;
        if let Operation::Sql { statement, .. } | Operation::SqlRead { statement, .. } = operation {
            let read_only = matches!(operation, Operation::SqlRead { .. });
            // The worker enforces sql_read and its own (possibly tighter)
            // parser limits. Avoid parsing when no role or table can be denied.
            if self.scope.is_some() || (!read_only && self.role != Role::Admin) {
                let parsed = SqlStatement::parse_with_limits(statement, &sql_limits())
                    .map_err(sql_failure)?;
                self.authorize_sql(&parsed, read_only)?;
            }
            return Ok(());
        }
        self.authorize_data(operation).map(|_| ())
    }

    fn authorize_admin(&self, operation: &Operation) -> Result<(), Failure> {
        if matches!(
            operation,
            Operation::ProjectWake
                | Operation::ProjectStatus
                | Operation::ProjectUsage
                | Operation::EconomyReclaim { .. }
        ) && (self.role != Role::Admin || self.scope.is_some())
        {
            return Err(Failure::Forbidden);
        }
        Ok(())
    }

    fn authorize_sql<'stmt, 'scope>(
        &'scope self,
        statement: &'stmt SqlStatement,
        read_only: bool,
    ) -> Result<SqlGrant<'stmt, 'scope>, Failure> {
        let required = match statement.kind() {
            SqlStatementKind::Query => Role::Read,
            SqlStatementKind::DataMutation => Role::Write,
            SqlStatementKind::Schema => Role::Admin,
        };
        if read_only && required != Role::Read {
            return Err(Failure::InvalidOperation);
        }
        if self.role < required {
            return Err(Failure::Forbidden);
        }
        let Some(scope) = &self.scope else {
            return Ok(SqlGrant::Unscoped);
        };
        if required == Role::Read {
            return statement
                .authorize_query(|table| scope.query_access(table))
                .map(SqlGrant::Query)
                .map_err(sql_failure);
        }
        let table = statement.isolated_table().ok_or(Failure::Forbidden)?;
        let filter = scope.sql_row_filters.get(table);
        if filter.is_some_and(|filter| !filter.allow_writes)
            || !CredentialScope::permits(scope.sql_tables.get(table), required)
        {
            return Err(Failure::Forbidden);
        }
        Ok(SqlGrant::Mutation(table, filter))
    }

    // Harbor and the worker each check their own policy.
    fn authorize_data(&self, operation: &Operation) -> Result<Option<Role>, Failure> {
        if let Operation::KvPutMany { entries } = operation {
            if !protocol::valid_put_many(entries) {
                return Err(Failure::InvalidRequest);
            }
        }
        if let Operation::KvGetMany { keys } = operation {
            // Bound the number of prefix lookups before evaluating scopes.
            if !(1..=64).contains(&keys.len()) {
                return Err(Failure::InvalidRequest);
            }
        }
        let required = match operation {
            Operation::KvKeys { .. }
            | Operation::KvGetMany { .. }
            | Operation::KvGet { .. }
            | Operation::DocumentGet { .. } => Role::Read,
            Operation::DocumentCreate { .. } => Role::Admin,
            Operation::KvPut { .. }
            | Operation::KvPutMany { .. }
            | Operation::KvComparePut { .. }
            | Operation::KvCompareDelete { .. }
            | Operation::KvDelete { .. }
            | Operation::DocumentInsert { .. }
            | Operation::DocumentReplace { .. }
            | Operation::DocumentDelete { .. } => Role::Write,
            Operation::Sql { .. }
            | Operation::SqlRead { .. }
            | Operation::ProjectPing
            | Operation::ProjectWake
            | Operation::ProjectStatus
            | Operation::ProjectUsage
            | Operation::EconomyReclaim { .. } => {
                return Ok(None);
            }
        };
        if self.role < required
            || self
                .scope
                .as_ref()
                .is_some_and(|scope| !scope.allows(operation, required))
        {
            return Err(Failure::Forbidden);
        }
        Ok(Some(required))
    }
}

type ProjectCredentials = HashMap<String, Arc<Credential>>;
pub(crate) type CredentialBook = HashMap<String, ProjectCredentials>;

pub(crate) fn authenticate<'a>(
    book: &'a CredentialBook,
    project: &str,
    id: &str,
    token: &str,
) -> Result<&'a Arc<Credential>, Failure> {
    let token = decode_secret(token).ok_or(Failure::Unauthorized)?;
    let actual: [u8; 32] = Sha256::digest(token).into();
    let credential = book
        .get(project)
        .and_then(|credentials| credentials.get(id))
        .ok_or(Failure::Unauthorized)?;
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| Failure::Internal)?
        .as_secs();
    if !bool::from(credential.digest.ct_eq(&actual)) || now >= credential.expires_unix_seconds {
        return Err(Failure::Unauthorized);
    }
    Ok(credential)
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct CredentialFile {
    projects: Vec<CredentialProject>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct CredentialProject {
    id: String,
    credentials: Vec<CredentialConfig>,
}

pub struct HostedProjects {
    pub projects: HashMap<String, Project>,
    pub idle_reaper: Option<Arc<IdleReaper>>,
    credentials: Arc<RwLock<CredentialBook>>,
}

pub struct Project {
    id: String,
    single_project: bool,
    storage: ProjectStorage,
    credentials: Arc<RwLock<CredentialBook>>,
    admission: Arc<Admission>,
    rate: Option<RateLimiter>,
    counters: RequestCounters,
    request_cpu: Option<request_cpu::Meter>,
}

impl HostedProjects {
    pub fn reload_credentials(&self, path: &Path) -> Result<(), Box<dyn std::error::Error>> {
        let book = load_credential_file(path, self.projects.keys().map(String::as_str))?;
        // Publish all projects at once after validating the complete candidate.
        let previous = std::mem::replace(&mut *self.credentials.write(), book);
        drop(previous);
        Ok(())
    }
}

// Owned by the listener, never by the server being scanned. This also
// joins the thread when listener setup fails before READY.
pub(super) struct IdleTask {
    reaper: Arc<IdleReaper>,
    thread: Option<std::thread::JoinHandle<()>>,
}

impl IdleTask {
    pub(super) fn stop(&mut self) -> io::Result<()> {
        if let Some(thread) = self.thread.take() {
            self.reaper.signal(IdleNotification::Stop);
            thread
                .join()
                .map_err(|_| io::Error::other("idle reaper panicked"))?;
        }
        Ok(())
    }
}

impl Drop for IdleTask {
    fn drop(&mut self) {
        let _ = self.stop();
    }
}

#[derive(Default)]
pub struct IdleReaper {
    // A wake published during a scan must survive until the next wait.
    notification: Mutex<IdleNotification>,
    changed: Condvar,
}

#[derive(Default, PartialEq, Eq)]
enum IdleNotification {
    #[default]
    Waiting,
    Reschedule,
    Stop,
}

impl IdleReaper {
    pub(super) fn start(
        self: &Arc<Self>,
        mut scan: impl FnMut() -> Option<Instant> + Send + 'static,
    ) -> io::Result<IdleTask> {
        let reaper = Arc::clone(self);
        let thread = std::thread::Builder::new()
            .name("emda-idle".into())
            .spawn(move || while reaper.wait(scan()) {})?;
        Ok(IdleTask {
            reaper: Arc::clone(self),
            thread: Some(thread),
        })
    }

    fn signal(&self, notification: IdleNotification) {
        let mut pending = self.notification.lock();
        if *pending != IdleNotification::Stop {
            *pending = notification;
            self.changed.notify_one();
        }
    }

    fn wait(&self, next: Option<Instant>) -> bool {
        let mut pending = self.notification.lock();
        while *pending == IdleNotification::Waiting {
            if let Some(deadline) = next {
                if self.changed.wait_until(&mut pending, deadline).timed_out() {
                    break;
                }
            } else {
                self.changed.wait(&mut pending);
            }
        }
        if *pending == IdleNotification::Stop {
            return false;
        }
        *pending = IdleNotification::Waiting;
        true
    }
}

pub(crate) fn load_credential_file<'a>(
    path: &Path,
    project_ids: impl Iterator<Item = &'a str>,
) -> Result<CredentialBook, Box<dyn std::error::Error>> {
    let source = super::read_json_file(path)?;
    validate_credential_file(&source, project_ids).map_err(Into::into)
}

fn validate_credential_file<'a>(
    source: &CredentialFile,
    project_ids: impl Iterator<Item = &'a str>,
) -> io::Result<CredentialBook> {
    let mut expected: HashSet<_> = project_ids.collect();
    if source.projects.len() != expected.len() {
        return Err(config_error(
            "credentials file must list every configured project once",
        ));
    }
    let mut book = HashMap::with_capacity(expected.len());
    let mut digests = HashSet::new();
    for project in &source.projects {
        if !expected.remove(project.id.as_str()) {
            return Err(config_error(
                "credentials file has an unknown or duplicate project",
            ));
        }
        book.insert(
            project.id.clone(),
            build_credentials(&project.credentials, &mut digests)?,
        );
    }
    Ok(book)
}

fn build_credentials(
    specs: &[CredentialConfig],
    digests: &mut HashSet<[u8; 32]>,
) -> io::Result<ProjectCredentials> {
    if specs.len() > 64 {
        return Err(config_error("too many project credentials"));
    }
    let mut credentials = HashMap::with_capacity(specs.len());
    for spec in specs {
        validate_id(&spec.id)?;
        if let Some(scope) = &spec.scope {
            scope.validate()?;
        }
        let digest = decode_secret(&spec.token_sha256)
            .ok_or_else(|| config_error("credential digest must be 64 lowercase hex digits"))?;
        if !digests.insert(digest)
            || credentials.contains_key(&spec.id)
            || spec.expires_unix_seconds == 0
        {
            return Err(config_error(
                "invalid or duplicate credential configuration",
            ));
        }
        credentials.insert(
            spec.id.clone(),
            Arc::new(Credential {
                digest,
                expires_unix_seconds: spec.expires_unix_seconds,
                role: spec.role,
                scope: spec.scope.clone(),
            }),
        );
    }
    Ok(credentials)
}

#[derive(Default)]
struct RequestCounters {
    admitted: AtomicU64,
    busy: AtomicU64,
    rate_limited: AtomicU64,
}

struct ProjectStorage {
    directory: PathBuf,
    // Replaced only when economy reclaim exchanges the data directory.
    usage_identity: Mutex<usage::Identity>,
    data_log_bytes: u64,
    sql_log_bytes: u64,
    max_live_keys: usize,
    max_live_key_bytes: usize,
    kv_shard: Option<KvShard>,
    kv_writes: Option<crate::kv_freeze::Gate>,
    economy_data_bytes: Option<u64>,
    economy_block_cache_bytes: Option<usize>,
    economy_group_commit: bool,
    economy_documents: bool,
    economy_sql: Option<EconomyAdmission>,
    economy_reclaim_max_grant_bytes: Option<u64>,
    /// Opt-in wait for an active reclaim, never beyond the request deadline.
    economy_reclaim_wait: Duration,
    economy_reclaim_reserve: bool,
    economy_inline_values: bool,
    economy_point_reads: bool,
    store_key: Option<zeroize::Zeroizing<[u8; 32]>>,
    #[cfg(feature = "packed-sql")]
    packed_sql: Option<PackedSql>,
    volume: Option<VolumeGuard>,
    idle_timeout: Option<Duration>,
    idle_reaper: Option<Arc<IdleReaper>>,
    wake_weight: usize,
    waking: Arc<AdmissionQueue>,
    state: Mutex<StorageState>,
}

struct VolumeGuard {
    device: u64,
    max_bytes: u64,
    luks2_uuid: Option<String>,
}

impl VolumeGuard {
    fn verify_device(&self, directory: &Path) -> io::Result<()> {
        ensure_private_directory(directory)?;
        if fs::metadata(directory)?.dev() != self.device {
            return Err(config_error(
                "project volume is missing or has changed device",
            ));
        }
        verify_volume_capacity(directory, self.max_bytes)?;
        if let Some(uuid) = &self.luks2_uuid {
            verify_luks2_device(self.device, uuid)?;
        }
        Ok(())
    }

    fn verify(&self, directory: &Path) -> io::Result<()> {
        self.verify_device(directory)?;
        for path in [directory.join("data"), directory.join("sql")] {
            ensure_private_directory(&path)?;
            if fs::metadata(&path)?.dev() != self.device {
                return Err(config_error(
                    "project volume is missing or a store uses another device",
                ));
            }
        }
        Ok(())
    }
}

fn valid_luks2_uuid(uuid: &str) -> bool {
    uuid.len() == 36
        && uuid.bytes().enumerate().all(|(index, byte)| {
            if matches!(index, 8 | 13 | 18 | 23) {
                byte == b'-'
            } else {
                byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase()
            }
        })
}

#[cfg(target_os = "linux")]
fn verify_luks2_device(device: u64, uuid: &str) -> io::Result<()> {
    let major = rustix::fs::major(device);
    let minor = rustix::fs::minor(device);
    let mapper_uuid = fs::read_to_string(format!("/sys/dev/block/{major}:{minor}/dm/uuid"))
        .map_err(|_| config_error("project volume requires a visible LUKS2 mapper device"))?;
    if !matches_luks2_mapper(&mapper_uuid, uuid) {
        return Err(config_error("project volume does not match its LUKS2 UUID"));
    }
    Ok(())
}

#[cfg(any(test, target_os = "linux"))]
fn matches_luks2_mapper(mapper_uuid: &str, uuid: &str) -> bool {
    let prefix = format!("CRYPT-LUKS2-{}-", uuid.replace('-', ""));
    mapper_uuid
        .trim_end_matches('\n')
        .strip_prefix(&prefix)
        .is_some_and(|name| !name.is_empty())
}

#[cfg(not(target_os = "linux"))]
fn verify_luks2_device(_device: u64, _uuid: &str) -> io::Result<()> {
    Err(config_error("luks2_volume_uuid requires Linux"))
}

#[cfg(target_os = "linux")]
fn verify_volume_capacity(directory: &Path, max_bytes: u64) -> io::Result<()> {
    // The Linux ext family shares this superblock magic.
    const EXT_SUPER_MAGIC: u64 = 0xef53;
    if rustix::fs::statfs(directory)?.f_type as u64 != EXT_SUPER_MAGIC {
        return Err(config_error(
            "a bounded project volume must be an ext filesystem",
        ));
    }
    let stats = rustix::fs::statvfs(directory)?;
    let total = u128::from(stats.f_blocks) * u128::from(stats.f_frsize);
    if total == 0 || total > u128::from(max_bytes) {
        return Err(config_error("project volume exceeds max_volume_bytes"));
    }
    Ok(())
}

#[cfg(not(target_os = "linux"))]
fn verify_volume_capacity(_directory: &Path, _max_bytes: u64) -> io::Result<()> {
    Err(config_error(
        "max_volume_bytes requires a Linux ext project volume",
    ))
}

struct ProjectStores {
    kind: StoreKind,
    recent_statements: Mutex<Vec<Arc<CachedStatement>>>,
}

// Held once per open project behind an `Arc`; the variant sizes do not matter.
#[allow(clippy::large_enum_variant)]
enum StoreKind {
    Plain { data: Store, sql: SqlStore },
    Economy(EconomyData),
}

/// A delta-mode data store and its maintenance worker. The worker is
/// declared first so it stops and joins before the store is dropped.
/// A reclaim that did not start (nothing staged; the project is served
/// again) or whose outcome is uncertain (recovery decides on reopen).
#[derive(Debug)]
enum ReclaimError {
    NotStarted(io::Error),
    Uncertain(io::Error),
}

impl ReclaimError {
    #[cfg(test)]
    fn kind(&self) -> io::ErrorKind {
        match self {
            Self::NotStarted(error) | Self::Uncertain(error) => error.kind(),
        }
    }
}

#[derive(Clone, Copy)]
struct EconomyOptions {
    block_cache_bytes: Option<usize>,
    group_commit: bool,
    reserve: bool,
    inline: bool,
    point_reads: bool,
    sql: bool,
}

struct EconomyData {
    reader: Option<Box<IsolatedSqlReader>>,
    worker: Option<DeltaMaintenanceWorker>,
    store: Arc<CheckpointStore>,
}

impl Drop for EconomyData {
    fn drop(&mut self) {
        if let Some(worker) = self.worker.take() {
            let worker = worker.stop();
            // Experimental diagnostics for this open, on standard error.
            let group = self.store.delta_group_commit_status();
            let reserve = self
                .store
                .delta_quota_status()
                .map_or(0, |status| status.reclaim_reserve_bytes);
            eprintln!(
                "ECONOMY_STATS {{\"group_commit\":{},\"group_syncs\":{},\"grouped_records\":{},\"largest_group\":{},\"single_commits\":{},\"refused\":{},\"queue_waits\":{},\"queue_rejections\":{},\"failed_groups\":{},\"capacity_waits\":{},\"capacity_rejections\":{},\"merges\":{},\"folds\":{},\"longest_step_ms\":{},\"longest_fold_ms\":{},\"worker_errors\":{},\"reclaim_reserve_bytes\":{}}}",
                group.enabled,
                group.group_syncs,
                group.grouped_records,
                group.largest_group,
                group.single_commits,
                group.refused,
                group.queue_waits,
                group.queue_rejections,
                group.failed_groups,
                worker.waits,
                worker.rejections,
                worker.merges,
                worker.folds,
                worker.longest_step.as_millis(),
                worker.longest_fold.as_millis(),
                worker.errors,
                reserve,
            );
        }
    }
}

impl ProjectStores {
    /// The plain data and SQL stores; economy projects refuse every path
    /// that needs them.
    fn plain(&self) -> io::Result<(&Store, &SqlStore)> {
        match &self.kind {
            StoreKind::Plain { data, sql } => Ok((data, sql)),
            StoreKind::Economy(_) => Err(io::Error::new(
                io::ErrorKind::Unsupported,
                "operation is not supported for economy data",
            )),
        }
    }
}

fn sql_limits() -> SqlLimits {
    SqlLimits {
        max_sql_bytes: 16_384,
        max_insert_rows: 64,
        max_mutation_rows: 64,
        max_select_rows: 128,
        max_sort_rows: 512,
        max_groups: 512,
        max_distinct_values: 512,
        max_subquery_values: 512,
        max_visited_rows: 4096,
        max_params: 256,
        max_text_bytes: 4096,
        ..SqlLimits::default()
    }
}

// At most one active statement per economy project. Bound both dimensions
// of retained row sets, including ORDER BY and GROUP BY, before execution.
fn economy_sql_limits() -> SqlLimits {
    SqlLimits {
        max_columns: 16,
        max_insert_rows: 32,
        max_mutation_rows: 32,
        max_select_rows: 64,
        max_sort_rows: 128,
        max_groups: 128,
        max_distinct_values: 128,
        max_subquery_values: 128,
        max_visited_rows: 512,
        max_text_bytes: 512,
        max_expr_depth: 16,
        max_tokens: 1024,
        ..sql_limits()
    }
}

const MAX_CACHED_STATEMENT_BYTES: usize = 512;

struct CachedStatement {
    // Only a replacement hint. A late completion can update its own
    // evicted entry, never a new statement occupying the same slot.
    referenced: AtomicBool,
    text: String,
    parsed: SqlStatement,
}

impl ProjectStores {
    fn remember_statement(&self, text: String, parsed: SqlStatement) {
        if text.len() > MAX_CACHED_STATEMENT_BYTES {
            return;
        }
        let mut recent = self.recent_statements.lock();
        // Two concurrent requests can parse the same text before either
        // finishes. Keep the first statement ID and its existing bound plan.
        if recent.iter().any(|entry| entry.text == text) {
            return;
        }
        // Give a busy pair a second chance. Otherwise a cycle of three
        // queries evicts the next query on every request. The next miss
        // can displace either entry that has not been looked up again.
        if recent.len() == 2 {
            let Some(victim) = recent
                .iter()
                .position(|entry| !entry.referenced.load(Ordering::Relaxed))
            else {
                for entry in recent.iter() {
                    entry.referenced.store(false, Ordering::Relaxed);
                }
                return;
            };
            recent.remove(victim);
        }
        if recent
            .last()
            .is_some_and(|prev| prev.text.len() + text.len() > MAX_CACHED_STATEMENT_BYTES)
        {
            recent.clear();
        }
        recent.push(Arc::new(CachedStatement {
            referenced: AtomicBool::new(true),
            text,
            parsed,
        }));
    }
}

struct StorageState {
    lifecycle: Lifecycle,
    last_use: Instant,
}

// SQL admission always precedes transaction admission. Waiting requests
// own neither a storage lease nor a transaction. The existing per-project
// in-flight limit also covers queued requests.
struct EconomyAdmission {
    sql: AdmissionQueue,
    transactions: AdmissionQueue,
    wait: Duration,
    statement_refusals: QueueRefusals,
    transaction_refusals: QueueRefusals,
    sql_storage_busy: AtomicU64,
}

const ECONOMY_TRANSACTIONS: usize = 4;

// Per-project diagnostics span idle closes and reclaim generations. Count
// only failures, without locking or sampling the successful request path.
#[derive(Default)]
struct QueueRefusals {
    full: AtomicU64,
    expired: AtomicU64,
    deadline: AtomicU64,
}

impl QueueRefusals {
    fn classify(&self, error: Failure, deadline: Instant) -> Failure {
        let (counter, response) = match error {
            Failure::Busy => (&self.full, Failure::Busy),
            Failure::Timeout if Instant::now() < deadline => (&self.expired, Failure::Busy),
            Failure::Timeout => (&self.deadline, Failure::Timeout),
            other => return other,
        };
        counter.fetch_add(1, Ordering::Relaxed);
        response
    }

    fn status(&self) -> Value {
        json!({
            "full": self.full.load(Ordering::Relaxed),
            "expired": self.expired.load(Ordering::Relaxed),
            "deadline": self.deadline.load(Ordering::Relaxed),
        })
    }
}

impl EconomyAdmission {
    fn new(wait: Duration) -> Self {
        Self {
            wait,
            statement_refusals: QueueRefusals::default(),
            transaction_refusals: QueueRefusals::default(),
            sql_storage_busy: AtomicU64::new(0),
            sql: AdmissionQueue::new(1, 8, 1),
            transactions: AdmissionQueue::new(ECONOMY_TRANSACTIONS, 8, ECONOMY_TRANSACTIONS),
        }
    }

    fn enter(
        &self,
        sql: bool,
        deadline: Instant,
    ) -> Result<(Option<QueuePermit<'_>>, QueuePermit<'_>), Failure> {
        let until = deadline.min(Instant::now() + self.wait);
        let statement = sql
            .then(|| self.sql.enter(1, until))
            .transpose()
            .map_err(|error| self.statement_refusals.classify(error, deadline))?;
        let transaction = self
            .transactions
            .enter(1, until)
            .map_err(|error| self.transaction_refusals.classify(error, deadline))?;
        Ok((statement, transaction))
    }
}

struct AdmissionQueue {
    max_running: usize,
    max_queued: usize,
    max_weight: usize,
    state: Mutex<QueueState>,
    changed: Condvar,
}

#[derive(Default)]
struct QueueState {
    running: usize,
    running_weight: usize,
    queued: VecDeque<Arc<()>>,
}

impl AdmissionQueue {
    fn new(max_running: usize, max_queued: usize, max_weight: usize) -> Self {
        Self {
            max_running,
            max_queued,
            max_weight,
            state: Mutex::new(QueueState::default()),
            changed: Condvar::new(),
        }
    }

    fn has_capacity(&self, state: &QueueState, weight: usize) -> bool {
        state.running < self.max_running && weight <= self.max_weight - state.running_weight
    }

    fn enter(&self, weight: usize, deadline: Instant) -> Result<QueuePermit<'_>, Failure> {
        let mut state = self.state.lock();
        if Instant::now() >= deadline {
            return Err(Failure::Timeout);
        }
        if self.has_capacity(&state, weight) && state.queued.is_empty() {
            state.running += 1;
            state.running_weight += weight;
            return Ok(QueuePermit {
                scheduler: self,
                weight,
            });
        }
        if state.queued.len() == self.max_queued {
            return Err(Failure::Busy);
        }
        let ticket = Arc::new(());
        state.queued.push_back(Arc::clone(&ticket));
        loop {
            if Instant::now() >= deadline {
                state.queued.retain(|queued| !Arc::ptr_eq(queued, &ticket));
                self.changed.notify_all();
                return Err(Failure::Timeout);
            }
            if self.has_capacity(&state, weight)
                && state
                    .queued
                    .front()
                    .is_some_and(|head| Arc::ptr_eq(head, &ticket))
            {
                state.queued.pop_front();
                state.running += 1;
                state.running_weight += weight;
                self.changed.notify_all();
                return Ok(QueuePermit {
                    scheduler: self,
                    weight,
                });
            }
            self.changed.wait_until(&mut state, deadline);
        }
    }
}

struct QueuePermit<'a> {
    scheduler: &'a AdmissionQueue,
    weight: usize,
}

impl Drop for QueuePermit<'_> {
    fn drop(&mut self) {
        let mut state = self.scheduler.state.lock();
        state.running -= 1;
        state.running_weight -= self.weight;
        self.scheduler.changed.notify_all();
    }
}

enum Lifecycle {
    Closed { retry_at: Option<Instant> },
    Transitioning,
    Opening(Arc<TransitionWait>),
    Reclaiming(Arc<TransitionWait>),
    Open(Arc<ProjectStores>),
}

// Only the generation published by the joined open or successful reclaim
// may serve its followers. A weak reference neither keeps storage awake
// nor prevents a subsequent reclaim from draining.
#[derive(Default)]
struct TransitionWait {
    ready: Condvar,
    published: std::sync::OnceLock<std::sync::Weak<ProjectStores>>,
}

const MAX_RECLAIM_WAITERS: usize = 8;

struct StoreLease<'a> {
    stores: Arc<ProjectStores>,
    idle_state: Option<&'a Mutex<StorageState>>,
}

impl Drop for StoreLease<'_> {
    fn drop(&mut self) {
        if let Some(state) = self.idle_state {
            state.lock().last_use = Instant::now();
        }
    }
}

struct Transition<'a> {
    storage: &'a ProjectStorage,
    finished: bool,
}

impl Transition<'_> {
    fn new(storage: &ProjectStorage) -> Transition<'_> {
        Transition {
            storage,
            finished: false,
        }
    }

    fn finish(self, lifecycle: Lifecycle) {
        self.complete(lifecycle, false);
    }

    fn complete(mut self, lifecycle: Lifecycle, reclaimed: bool) {
        let mut state = self.storage.state.lock();
        let opened = matches!(lifecycle, Lifecycle::Open(_));
        if let Lifecycle::Opening(wait) | Lifecycle::Reclaiming(wait) = &state.lifecycle {
            if reclaimed || matches!(state.lifecycle, Lifecycle::Opening(_)) {
                if let Lifecycle::Open(stores) = &lifecycle {
                    let _ = wait.published.set(Arc::downgrade(stores));
                }
            }
            wait.ready.notify_all();
        }
        state.lifecycle = lifecycle;
        state.last_use = Instant::now();
        self.finished = true;
        drop(state);
        // A reaper pass during the transition sees no deadline. Re-arm it
        // whenever the project returns to service, including reclaim rollback.
        if opened {
            if let Some(reaper) = &self.storage.idle_reaper {
                reaper.signal(IdleNotification::Reschedule);
            }
        }
    }
}

impl Drop for Transition<'_> {
    fn drop(&mut self) {
        if self.finished {
            return;
        }
        let mut state = self.storage.state.lock();
        if let Lifecycle::Opening(wait) | Lifecycle::Reclaiming(wait) = &state.lifecycle {
            wait.ready.notify_all();
        }
        if matches!(
            state.lifecycle,
            Lifecycle::Transitioning | Lifecycle::Opening(_) | Lifecycle::Reclaiming(_)
        ) {
            state.lifecycle = Lifecycle::Closed { retry_at: None };
        }
    }
}

impl ProjectStorage {
    fn cached_statement(&self, text: &str) -> Option<Arc<CachedStatement>> {
        if text.len() > MAX_CACHED_STATEMENT_BYTES {
            return None;
        }
        let state = self.state.lock();
        let Lifecycle::Open(stores) = &state.lifecycle else {
            return None;
        };
        stores
            .recent_statements
            .lock()
            .iter()
            .rev()
            .find(|entry| entry.text == text)
            .cloned()
    }

    fn open_stores(&self, deadline: Option<Instant>) -> io::Result<Arc<ProjectStores>> {
        check_wake_deadline(deadline)?;
        // Revalidate on every wake. Project files are never supplied by a request.
        let root = self.directory.parent().expect("project has a data root");
        ensure_private_directory(root)?;
        kv_shard::require_servable(root)?;
        ensure_private_directory(&self.directory)?;
        kv_shard::require_servable(&self.directory)?;
        if let Some(volume) = &self.volume {
            volume.verify(&self.directory)?;
        }
        if let Some(quota) = self.economy_data_bytes {
            let path = self.directory.join("data");
            return open_economy_data(&path, quota, self.economy_options()).map(|economy| {
                Arc::new(ProjectStores {
                    kind: StoreKind::Economy(economy),
                    recent_statements: Mutex::default(),
                })
            });
        }
        let mut data = open_project_store(
            &self.directory.join("data"),
            self.data_log_bytes,
            self.max_live_keys,
            self.max_live_key_bytes,
            self.store_key.as_deref(),
        )?;
        check_wake_deadline(deadline)?;
        let mut sql = open_project_store(
            &self.directory.join("sql"),
            self.sql_log_bytes,
            self.max_live_keys,
            self.max_live_key_bytes,
            self.store_key.as_deref(),
        )?;
        check_wake_deadline(deadline)?;
        kv_shard::bind(&mut data, &mut sql, self.kv_shard.as_ref())?;
        let sql = SqlStore::new(sql, sql_limits()).map_err(io::Error::other)?;
        #[cfg(feature = "packed-sql")]
        let sql = if let Some(packed) = &self.packed_sql {
            let sql = sql.with_packed_rebuild_worker(Arc::clone(&packed.worker));
            let artifact = self.directory.join("sql").join(PACKED_SQL_FILE);
            match sql.database().attach_packed_scans(
                &packed.table,
                &artifact,
                *packed.key,
                deadline,
            ) {
                Ok(false) if artifact.is_file() => sql.request_packed_rebuild(),
                Ok(_) => {}
                Err(error) => eprintln!("emda-server packed SQL attach failed: {error}"),
            }
            check_wake_deadline(deadline)?;
            sql
        } else {
            sql
        };
        Ok(Arc::new(ProjectStores {
            kind: StoreKind::Plain { data, sql },
            recent_statements: Mutex::default(),
        }))
    }

    fn lease(&self, deadline: Instant) -> Result<StoreLease<'_>, Failure> {
        self.lease_with_wait(deadline, Duration::ZERO)
    }

    fn lease_with_wait(
        &self,
        deadline: Instant,
        wait_limit: Duration,
    ) -> Result<StoreLease<'_>, Failure> {
        let mut state = self
            .state
            .try_lock_until(deadline)
            .ok_or(Failure::Timeout)?;
        if Instant::now() >= deadline {
            return Err(Failure::Timeout);
        }
        let idle_state = self.idle_timeout.map(|_| &self.state);
        match &state.lifecycle {
            Lifecycle::Open(stores) => {
                return Ok(StoreLease {
                    stores: Arc::clone(stores),
                    idle_state,
                });
            }
            Lifecycle::Opening(active) | Lifecycle::Reclaiming(active) => {
                let opening = matches!(state.lifecycle, Lifecycle::Opening(_));
                let budget = if opening {
                    Duration::from_millis(100)
                } else {
                    // One lifecycle owner and one Arc per admitted waiter.
                    // The state lock serializes admission. No waiter owns a lease.
                    if wait_limit.is_zero() || Arc::strong_count(active) > MAX_RECLAIM_WAITERS {
                        return Err(Failure::Busy);
                    }
                    wait_limit
                };
                let wait = Arc::clone(active);
                let until = deadline.min(Instant::now() + budget);
                while matches!(&state.lifecycle,
                    Lifecycle::Opening(current) | Lifecycle::Reclaiming(current)
                    if Arc::ptr_eq(current, &wait))
                {
                    if Instant::now() >= until {
                        break;
                    }
                    wait.ready.wait_until(&mut state, until);
                }
                // Notification does not reserve a lease. Idle close, a new
                // wake or reclaim may win the mutex before this follower.
                let now = Instant::now();
                if now >= deadline {
                    return Err(Failure::Timeout);
                }
                if now >= until {
                    return Err(Failure::Busy);
                }
                return match &state.lifecycle {
                    Lifecycle::Open(stores)
                        if wait.published.get().is_some_and(|generation| {
                            generation.ptr_eq(&Arc::downgrade(stores))
                        }) =>
                    {
                        Ok(StoreLease {
                            stores: Arc::clone(stores),
                            idle_state,
                        })
                    }
                    Lifecycle::Closed { retry_at: Some(_) } if opening => Err(Failure::Unavailable),
                    _ => Err(Failure::Busy),
                };
            }
            Lifecycle::Transitioning => return Err(Failure::Busy),
            Lifecycle::Closed {
                retry_at: Some(time),
            } if Instant::now() < *time => {
                return Err(Failure::Unavailable);
            }
            Lifecycle::Closed { .. } => {}
        }
        state.lifecycle = Lifecycle::Transitioning;
        drop(state);
        let transition = Transition::new(self);
        let _wake = self.waking.enter(self.wake_weight, deadline)?;
        self.state.lock().lifecycle = Lifecycle::Opening(Arc::default());
        match self.open_stores(Some(deadline)) {
            Ok(stores) => {
                transition.finish(Lifecycle::Open(Arc::clone(&stores)));
                if Instant::now() >= deadline {
                    return Err(Failure::Timeout);
                }
                Ok(StoreLease { stores, idle_state })
            }
            Err(error) if error.kind() == io::ErrorKind::TimedOut && Instant::now() >= deadline => {
                Err(Failure::Timeout)
            }
            Err(error) => {
                transition.finish(Lifecycle::Closed {
                    retry_at: Some(Instant::now() + Duration::from_secs(1)),
                });
                eprintln!(
                    "emda-server project wake failed for {}: {error}",
                    self.directory.display()
                );
                Err(Failure::Unavailable)
            }
        }
    }

    fn reap_idle(&self, now: Instant) -> Option<Instant> {
        let idle_timeout = self.idle_timeout?;
        let mut state = self.state.lock();
        let Lifecycle::Open(stores) = &state.lifecycle else {
            return None;
        };
        let deadline = state.last_use + idle_timeout;
        if now < deadline {
            return Some(deadline);
        }
        if Arc::strong_count(stores) != 1 {
            return Some(now + (idle_timeout / 2).min(Duration::from_secs(1)));
        }
        let stores = std::mem::replace(&mut state.lifecycle, Lifecycle::Transitioning);
        drop(state);
        let transition = Transition::new(self);
        drop(stores);
        transition.finish(Lifecycle::Closed { retry_at: None });
        None
    }

    /// Experimental, operator-triggered: reclaims this project's economy
    /// data into a compacted generation. Data requests get retryable
    /// `Busy` unless the project opts into a bounded wait.
    /// The original request deadline bounds draining, including lock
    /// acquisition. On expiry restore the stores without staging anything.
    fn reclaim_economy_data(
        &self,
        grant: u64,
        deadline: Instant,
    ) -> Result<database_engine::DeltaReclaimReport, ReclaimError> {
        use ReclaimError::{NotStarted, Uncertain};
        let (Some(quota), Some(max_grant)) = (
            self.economy_data_bytes,
            self.economy_reclaim_max_grant_bytes,
        ) else {
            return Err(NotStarted(io::Error::new(
                io::ErrorKind::Unsupported,
                "reclaim is not enabled for this project",
            )));
        };
        if grant > max_grant {
            return Err(NotStarted(io::Error::new(
                io::ErrorKind::InvalidInput,
                "reclaim grant exceeds the configured maximum",
            )));
        }
        // A timed lock may succeed immediately even for an expired deadline.
        // In that case leave admission and the idle timer untouched.
        let expired = || {
            NotStarted(io::Error::new(
                io::ErrorKind::TimedOut,
                "reclaim deadline expired before closing admission",
            ))
        };
        let mut state = self.state.try_lock_until(deadline).ok_or_else(expired)?;
        if Instant::now() >= deadline {
            return Err(expired());
        }
        let stores = match std::mem::replace(&mut state.lifecycle, Lifecycle::Transitioning) {
            Lifecycle::Open(stores) => stores,
            other => {
                let busy = matches!(
                    other,
                    Lifecycle::Transitioning | Lifecycle::Opening(_) | Lifecycle::Reclaiming(_)
                );
                state.lifecycle = other;
                return Err(NotStarted(if busy {
                    io::Error::new(io::ErrorKind::WouldBlock, "project is busy")
                } else {
                    io::Error::new(
                        io::ErrorKind::NotConnected,
                        "economy data is not open; reclaim an open project",
                    )
                }));
            }
        };
        if !self.economy_reclaim_wait.is_zero() {
            state.lifecycle = Lifecycle::Reclaiming(Arc::default());
        }
        drop(state);
        let transition = Transition::new(self);
        // Drain leases (in-flight requests) with a deadline.
        // Check short leases promptly, then back off on slow I/O. Check the
        // deadline again after sleeping, even if the last lease just ended.
        let mut delay = Duration::from_micros(100);
        loop {
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                transition.finish(Lifecycle::Open(stores));
                return Err(NotStarted(io::Error::new(
                    io::ErrorKind::WouldBlock,
                    "requests did not drain before the reclaim deadline; nothing was staged",
                )));
            }
            if Arc::strong_count(&stores) == 1 {
                break;
            }
            std::thread::sleep(delay.min(remaining));
            delay = (delay * 2).min(Duration::from_millis(5));
        }
        let ProjectStores { kind, .. } = Arc::into_inner(stores).expect("sole stores handle");
        let StoreKind::Economy(economy) = kind else {
            unreachable!("economy_data_bytes implies economy stores")
        };
        let path = self.directory.join("data");
        let open = |store: CheckpointStore| {
            start_economy_data(store, quota, self.economy_options()).map(|economy| {
                Lifecycle::Open(Arc::new(ProjectStores {
                    kind: StoreKind::Economy(economy),
                    recent_statements: Mutex::default(),
                }))
            })
        };
        // The worker is stopped and joined before the store is taken.
        let store = match economy.into_store() {
            Ok(store) => store,
            Err(error) => return Err(NotStarted(error)),
        };
        match store.reclaim_delta(&self.directory.join("data.reclaim"), grant) {
            Ok((store, report)) => match open(store) {
                Ok(lifecycle) => {
                    // The verified new generation now holds the data path.
                    self.refresh_data_identity();
                    transition.complete(lifecycle, true);
                    Ok(report)
                }
                // Reclaimed, but not serving: reopening will retry.
                Err(error) => Err(Uncertain(error)),
            },
            Err((Some(store), error)) => match open(*store) {
                Ok(lifecycle) => {
                    transition.finish(lifecycle);
                    Err(NotStarted(error))
                }
                Err(reopen) => Err(Uncertain(reopen)),
            },
            Err((None, error)) => {
                // Staging had begun: recovery decides which generation is
                // current; when it cannot prove it, the project stays closed.
                match open_economy_data(&path, quota, self.economy_options()) {
                    Ok(economy) => {
                        // Either generation may now hold the data path.
                        self.refresh_data_identity();
                        transition.finish(Lifecycle::Open(Arc::new(ProjectStores {
                            kind: StoreKind::Economy(economy),
                            recent_statements: Mutex::default(),
                        })));
                    }
                    Err(recovery) => {
                        eprintln!(
                            "economy data reclaim of {} failed and recovery refused: {recovery}",
                            path.display()
                        );
                        transition.finish(Lifecycle::Closed { retry_at: None });
                    }
                }
                Err(Uncertain(error))
            }
        }
    }

    fn economy_options(&self) -> EconomyOptions {
        EconomyOptions {
            block_cache_bytes: self.economy_block_cache_bytes,
            group_commit: self.economy_group_commit,
            reserve: self.economy_reclaim_reserve,
            inline: self.economy_inline_values,
            point_reads: self.economy_point_reads,
            sql: self.economy_sql.is_some(),
        }
    }

    // After reclaim or its recovery, the data directory may be another
    // inode; usage measurement verifies directory identities.
    fn refresh_data_identity(&self) {
        match usage::Identity::capture(&self.directory) {
            Ok(identity) => *self.usage_identity.lock() = identity,
            Err(error) => eprintln!(
                "economy reclaim could not refresh the usage identity of {}: {error}",
                self.directory.display()
            ),
        }
    }

    /// On shutdown, after every request finished: closes open economy data
    /// so its maintenance worker stops and joins before the process exits.
    /// Waits up to `limit` for handler threads to release the stores.
    fn close_economy_data(&self, limit: Duration) -> bool {
        if self.economy_data_bytes.is_none() {
            return true;
        }
        let until = Instant::now() + limit;
        loop {
            let mut state = self.state.lock();
            let ready = match &state.lifecycle {
                Lifecycle::Closed { .. } => return true,
                Lifecycle::Open(stores) => Arc::strong_count(stores) == 1,
                Lifecycle::Opening(_) | Lifecycle::Transitioning | Lifecycle::Reclaiming(_) => {
                    false
                }
            };
            if ready {
                let stores = std::mem::replace(&mut state.lifecycle, Lifecycle::Transitioning);
                drop(state);
                let transition = Transition::new(self);
                drop(stores);
                transition.finish(Lifecycle::Closed { retry_at: None });
                return true;
            }
            drop(state);
            if Instant::now() >= until {
                return false;
            }
            std::thread::sleep(Duration::from_millis(10));
        }
    }
}

fn check_wake_deadline(deadline: Option<Instant>) -> io::Result<()> {
    if deadline.is_some_and(|deadline| Instant::now() >= deadline) {
        return Err(io::Error::new(
            io::ErrorKind::TimedOut,
            "project wake deadline exceeded",
        ));
    }
    Ok(())
}

impl Config {
    pub fn maintenance_volume(&self) -> io::Result<(PathBuf, Option<&Path>)> {
        let [spec] = self.projects.as_slice() else {
            return Err(config_error("maintenance requires exactly one project"));
        };
        validate_id(&spec.id)?;
        ensure_private_directory(&self.data_root)?;
        let max_bytes = spec
            .max_volume_bytes
            .filter(|value| *value > 0)
            .ok_or_else(|| config_error("maintenance requires a bounded project volume"))?;
        let path = self.data_root.join(&spec.id);
        ensure_private_directory(&path)?;
        let device = path.metadata()?.dev();
        if device == self.data_root.metadata()?.dev() {
            return Err(config_error(
                "maintenance requires a dedicated project filesystem",
            ));
        }
        VolumeGuard {
            device,
            max_bytes,
            luks2_uuid: spec.luks2_volume_uuid.clone(),
        }
        .verify(&path)?;
        Ok((path, spec.store_key_file.as_deref()))
    }

    pub fn open_projects(
        &self,
        single_project: bool,
    ) -> Result<HostedProjects, Box<dyn std::error::Error>> {
        let max_wake_weight = self
            .max_total_wake_weight
            .unwrap_or(self.max_concurrent_wakes);
        if !(1..=128).contains(&self.max_connections)
            || !(100..=60_000).contains(&self.timeout_ms)
            || self
                .credentials_poll_ms
                .is_some_and(|ms| self.credentials_file.is_none() || !(100..=60_000).contains(&ms))
            || !(1..=128).contains(&self.max_concurrent_wakes)
            || self.max_queued_wakes > 128
            || max_wake_weight == 0
            || !(1..=128).contains(&self.projects.len())
            || (single_project && self.projects.len() != 1)
        {
            return Err(config_error("invalid server limits").into());
        }
        ensure_private_directory(&self.data_root)?;
        kv_shard::require_servable(&self.data_root)?;

        let mut project_ids = HashSet::new();
        for spec in &self.projects {
            validate_id(&spec.id)?;
            #[cfg(feature = "packed-sql")]
            if spec.packed_sql.as_ref().is_some_and(|packed| {
                !packed.key_file.is_absolute()
                    || packed.table.is_empty()
                    || packed.table.len() > database_engine::sql::MAX_SQL_IDENTIFIER_BYTES
                    || spec.store_key_file.is_some()
                    || spec.kv_shard.is_some()
                    || spec.economy_data_bytes.is_some()
            }) {
                return Err(config_error("invalid packed SQL configuration").into());
            }

            if !project_ids.insert(&spec.id)
                || !(1..=self.max_connections).contains(&spec.max_in_flight)
                || !(1..=max_wake_weight).contains(&spec.wake_weight)
                || spec.request_rate.is_some_and(|rate| !rate.valid())
                || spec
                    .idle_timeout_ms
                    .is_some_and(|ms| !(100..=86_400_000).contains(&ms))
                || (self.credentials_file.is_some() && !spec.credentials.is_empty())
                || (self.credentials_file.is_none() && spec.credentials.is_empty())
                || spec.max_volume_bytes == Some(0)
                || spec
                    .luks2_volume_uuid
                    .as_ref()
                    .is_some_and(|uuid| spec.max_volume_bytes.is_none() || !valid_luks2_uuid(uuid))
                || spec
                    .store_key_file
                    .as_ref()
                    .is_some_and(|path| !path.is_absolute())
                || spec.data_log_bytes < 4096
                || spec.sql_log_bytes < 4096
                || spec
                    .data_log_bytes
                    .checked_add(spec.sql_log_bytes)
                    .is_none()
                || !(1..=1_000_000).contains(&spec.max_live_keys_per_store)
                || spec.max_live_key_bytes_per_store.is_some_and(|bytes| {
                    spec.economy_data_bytes.is_some() || !(1..=(64 << 20)).contains(&bytes)
                })
                || spec
                    .economy_block_cache_bytes
                    .is_some_and(|bytes| bytes > DEFAULT_CHECKPOINT_BLOCK_CACHE_BYTES)
                || spec
                    .economy_admission_wait_ms
                    .is_some_and(|ms| spec.economy_sql != Some(true) || !(1..=500).contains(&ms))
                || spec.economy_reclaim_wait_ms.is_some_and(|ms| ms > 500)
                || ((spec.economy_block_cache_bytes.is_some()
                    || spec.economy_reclaim_wait_ms.is_some()
                    || spec.economy_documents.is_some()
                    || spec.economy_sql.is_some()
                    || spec.economy_group_commit.is_some()
                    || spec.economy_reclaim_max_grant_bytes.is_some()
                    || spec.economy_reclaim_reserve.is_some()
                    || spec.economy_inline_values.is_some()
                    || spec.economy_point_reads.is_some())
                    && spec.economy_data_bytes.is_none())
                || (spec.economy_point_reads == Some(true)
                    && (spec.economy_inline_values != Some(true)
                        || spec.economy_block_cache_bytes != Some(0)))
                || (spec.economy_inline_values == Some(true)
                    && spec.economy_reclaim_reserve == Some(false))
                || spec.economy_data_bytes.is_some_and(|bytes| {
                    // Economy data has no encryption, shards or packed SQL.
                    bytes < 1024 * 1024 || spec.store_key_file.is_some() || spec.kv_shard.is_some()
                })
                || spec
                    .kv_shard
                    .as_ref()
                    .is_some_and(|shard| !shard.valid() || spec.max_live_keys_per_store < 2)
            {
                return Err(config_error("invalid or duplicate project configuration").into());
            }
        }

        let book = if let Some(path) = &self.credentials_file {
            load_credential_file(path, project_ids.into_iter().map(String::as_str))?
        } else {
            let mut digests = HashSet::new();
            self.projects
                .iter()
                .map(|spec| {
                    Ok((
                        spec.id.clone(),
                        build_credentials(&spec.credentials, &mut digests)?,
                    ))
                })
                .collect::<io::Result<_>>()?
        };
        let credentials = Arc::new(RwLock::new(book));
        let layouts = self.prepare_project_layouts()?;
        let mut opened = HashMap::new();
        let idle_reaper = layouts
            .iter()
            .any(|(spec, ..)| spec.idle_timeout_ms.is_some())
            .then(|| Arc::new(IdleReaper::default()));
        let waking = Arc::new(AdmissionQueue::new(
            self.max_concurrent_wakes,
            self.max_queued_wakes,
            max_wake_weight,
        ));
        for (spec, directory, volume) in layouts {
            let kv_writes = spec
                .kv_shard
                .as_ref()
                .map(|_| crate::kv_freeze::Gate::load(&directory))
                .transpose()?;
            let mut storage = ProjectStorage {
                usage_identity: Mutex::new(usage::Identity::capture(&directory)?),
                directory,
                data_log_bytes: spec.data_log_bytes,
                sql_log_bytes: spec.sql_log_bytes,
                max_live_keys: spec.max_live_keys_per_store,
                max_live_key_bytes: spec.max_live_key_bytes_per_store.unwrap_or(8 << 20),
                kv_shard: spec.kv_shard.clone(),
                kv_writes,
                economy_data_bytes: spec.economy_data_bytes,
                economy_block_cache_bytes: spec.economy_block_cache_bytes,
                // Economy defaults: group commit, reclaim (no extra quota
                // unless configured) and the reclaim reserve are on.
                economy_group_commit: spec.economy_group_commit.unwrap_or(true),
                economy_documents: spec.economy_documents.unwrap_or(false),
                economy_sql: spec.economy_sql.unwrap_or(false).then(|| {
                    EconomyAdmission::new(Duration::from_millis(
                        spec.economy_admission_wait_ms.unwrap_or(50),
                    ))
                }),
                economy_reclaim_max_grant_bytes: spec
                    .economy_data_bytes
                    .map(|_| spec.economy_reclaim_max_grant_bytes.unwrap_or(0)),
                economy_reclaim_wait: Duration::from_millis(
                    spec.economy_reclaim_wait_ms.unwrap_or(0),
                ),
                economy_reclaim_reserve: spec.economy_reclaim_reserve.unwrap_or(true),
                economy_inline_values: spec.economy_inline_values.unwrap_or(false),
                economy_point_reads: spec.economy_point_reads.unwrap_or(false),
                store_key: spec
                    .store_key_file
                    .as_deref()
                    .map(crate::encrypted_backup::load_key)
                    .transpose()?,
                #[cfg(feature = "packed-sql")]
                packed_sql: spec
                    .packed_sql
                    .as_ref()
                    .map(|packed| {
                        Ok::<_, io::Error>(PackedSql {
                            table: packed.table.clone(),
                            key: crate::encrypted_backup::load_key(&packed.key_file)?,
                            worker: Arc::default(),
                        })
                    })
                    .transpose()?,
                volume,
                idle_timeout: spec.idle_timeout_ms.map(Duration::from_millis),
                idle_reaper: spec.idle_timeout_ms.and(idle_reaper.clone()),
                wake_weight: spec.wake_weight,
                waking: Arc::clone(&waking),
                state: Mutex::new(StorageState {
                    lifecycle: Lifecycle::Closed { retry_at: None },
                    last_use: Instant::now(),
                }),
            };
            if storage.idle_timeout.is_none() {
                let stores = storage.open_stores(None)?;
                storage.state.get_mut().lifecycle = Lifecycle::Open(stores);
            }
            opened.insert(
                spec.id.clone(),
                Project {
                    id: spec.id.clone(),
                    single_project,
                    storage,
                    credentials: Arc::clone(&credentials),
                    admission: Arc::new(Admission::new(spec.max_in_flight)),
                    counters: RequestCounters::default(),
                    request_cpu: spec.measure_request_cpu.then(request_cpu::Meter::default),
                    rate: spec
                        .request_rate
                        .map(|rate| RateLimiter::new(rate, Instant::now())),
                },
            );
        }
        Ok(HostedProjects {
            projects: opened,
            idle_reaper,
            credentials,
        })
    }

    fn prepare_project_layouts(
        &self,
    ) -> io::Result<Vec<(&ProjectConfig, PathBuf, Option<VolumeGuard>)>> {
        let root_device = fs::metadata(&self.data_root)?.dev();
        let mut volume_owners = HashMap::new();
        let mut layouts = Vec::with_capacity(self.projects.len());
        for spec in &self.projects {
            let directory = self.data_root.join(&spec.id);
            let volume = if let Some(max_bytes) = spec.max_volume_bytes {
                ensure_private_directory(&directory)?;
                let device = fs::metadata(&directory)?.dev();
                if device == root_device || volume_owners.insert(device, spec.id.as_str()).is_some()
                {
                    return Err(config_error(
                        "bounded projects require a dedicated filesystem",
                    ));
                }
                let volume = VolumeGuard {
                    device,
                    max_bytes,
                    luks2_uuid: spec.luks2_volume_uuid.clone(),
                };
                volume.verify_device(&directory)?;
                Some(volume)
            } else {
                create_private_directory(&directory)?;
                None
            };
            layouts.push((spec, directory, volume));
        }

        for (spec, directory, volume) in &layouts {
            kv_shard::require_servable(directory)?;
            for path in [
                directory.to_owned(),
                directory.join("data"),
                directory.join("sql"),
            ] {
                create_private_directory(&path)?;
                if volume_owners
                    .get(&fs::metadata(&path)?.dev())
                    .is_some_and(|owner| *owner != spec.id.as_str())
                {
                    return Err(config_error(
                        "project path shares another project's dedicated volume",
                    ));
                }
                if path != *directory {
                    validate_project_store(&path)?;
                }
            }
            if let Some(volume) = volume {
                volume.verify(directory)?;
            }
        }
        Ok(layouts)
    }
}

fn open_project_store(
    path: &Path,
    log_bytes: u64,
    live_keys: usize,
    live_key_bytes: usize,
    store_key: Option<&[u8; 32]>,
) -> io::Result<Store> {
    validate_project_store(path)?;
    let store = if let Some(key) = store_key {
        Store::open_encrypted_with_limits(
            path,
            key,
            StoreRecoveryLimits {
                max_log_bytes: Some(log_bytes),
                max_live_keys: Some(live_keys),
                max_live_key_bytes: Some(live_key_bytes),
                ..Default::default()
            },
        )?
    } else {
        Store::open_with_resource_limits(
            path,
            Some(log_bytes),
            Some(live_keys),
            Some(live_key_bytes),
        )?
    };
    // Ordinary transactions share the store's existing aggregate reservation.
    // A single transaction may use more when the project admits larger live sets.
    store.set_transaction_snapshot_limits(
        live_keys.min(database_engine::MAX_SNAPSHOT_TOTAL_KEYS),
        live_key_bytes.min(database_engine::MAX_SNAPSHOT_TOTAL_KEY_BYTES),
    )?;
    Ok(store)
}

pub(super) fn validate_project_store(path: &Path) -> io::Result<()> {
    ensure_private_directory(path)?;
    let mut has_lock = false;
    let mut has_records = false;
    let mut has_witness = false;
    for entry in fs::read_dir(path)? {
        let entry = entry?;
        has_lock |= entry.file_name() == "store.lock";
        has_records |= entry.file_name() == "records.log";
        has_witness |= entry.file_name() == "commit.state";
        let info = fs::symlink_metadata(entry.path())?;
        if !info.is_file() || info.nlink() != 1 || info.uid() != rustix::process::geteuid().as_raw()
        {
            return Err(config_error(
                "project storage must contain regular, unlinked files",
            ));
        }
    }
    if (has_lock || has_witness) && !has_records {
        return Err(config_error(
            "initialized project store lost its records log",
        ));
    }
    Ok(())
}

#[cfg(feature = "packed-sql")]
pub(crate) fn prepare_packed_sql(args: &[std::ffi::OsString]) -> io::Result<()> {
    let [directory, table, key_file] = args else {
        return Err(config_error(
            "usage: emda-server prepare-packed-sql SQL_DIRECTORY TABLE KEY_FILE",
        ));
    };
    let directory = Path::new(directory);
    ensure_private_directory(directory)?;
    validate_project_store(directory)?;
    if !directory.join("records.log").is_file() {
        return Err(config_error(
            "packed SQL preparation requires an existing SQL store",
        ));
    }
    let table = table
        .to_str()
        .ok_or_else(|| config_error("table name must be UTF-8"))?;
    let key = crate::encrypted_backup::load_key(Path::new(key_file))?;
    let store = Store::open(directory)?;
    let db = SqlDatabase::new(DocumentDatabase::new(&store));
    if !db
        .enable_packed_scans(table, &directory.join(PACKED_SQL_FILE), *key)
        .map_err(io::Error::other)?
    {
        return Err(config_error("packed SQL projection could not be prepared"));
    }
    Ok(())
}

fn create_private_directory(path: &Path) -> io::Result<()> {
    match DirBuilder::new().mode(0o700).create(path) {
        Ok(()) => {}
        Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {}
        Err(error) => return Err(error),
    }
    ensure_private_directory(path)
}

pub(crate) fn validate_id(id: &str) -> io::Result<()> {
    if id.is_empty()
        || id.len() > 48
        || !id
            .bytes()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'-')
    {
        return Err(config_error("invalid project or credential identifier"));
    }
    Ok(())
}

fn config_error(message: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, message)
}

pub(super) fn ensure_private_directory(path: &Path) -> io::Result<()> {
    let info = fs::symlink_metadata(path)?;
    if !info.is_dir()
        || info.permissions().mode() & 0o077 != 0
        || info.uid() != rustix::process::geteuid().as_raw()
    {
        return Err(config_error(
            "data directories must be real, private directories",
        ));
    }
    Ok(())
}

fn decode_secret(input: &str) -> Option<[u8; 32]> {
    protocol::from_hex_array(input)
}

pub struct Admission {
    in_flight: AtomicUsize,
    limit: usize,
}

impl Admission {
    pub fn new(limit: usize) -> Self {
        Self {
            in_flight: AtomicUsize::new(0),
            limit,
        }
    }

    pub fn is_idle(&self) -> bool {
        self.in_flight.load(Ordering::Acquire) == 0
    }

    pub fn enter(self: &Arc<Self>) -> Option<Permit> {
        let mut current = self.in_flight.load(Ordering::Relaxed);
        while current < self.limit {
            match self.in_flight.compare_exchange_weak(
                current,
                current + 1,
                Ordering::AcqRel,
                Ordering::Relaxed,
            ) {
                Ok(_) => return Some(Permit(Arc::clone(self))),
                Err(value) => current = value,
            }
        }
        None
    }
}

pub struct Permit(Arc<Admission>);

impl Drop for Permit {
    fn drop(&mut self) {
        self.0.in_flight.fetch_sub(1, Ordering::Release);
    }
}

impl Project {
    pub fn export_replication(
        &self,
        sql: bool,
        start: u64,
        path: &Path,
        key: &[u8; 32],
        limits: database_engine::FullLogBackupLimits,
    ) -> Result<Option<()>, database_engine::PublicationFailure> {
        let Some(stores) = self.replication_stores() else {
            return Ok(None);
        };
        let (data, sql_store) = stores
            .plain()
            .map_err(database_engine::PublicationFailure::NotPublished)?;
        let store = if sql { sql_store.store() } else { data };
        store.try_export_encrypted_log_page(start, path, key, limits)
    }

    pub fn replication_checkpoint(
        &self,
        key: &[u8; 32],
        max_scan_bytes: u64,
    ) -> io::Result<Option<[u8; 120]>> {
        self.replication_stores()
            .map(|stores| {
                let (data, sql) = stores.plain()?;
                database_engine::capture_encrypted_project_checkpoint(
                    data,
                    sql.store(),
                    key,
                    max_scan_bytes,
                )
            })
            .transpose()
    }

    fn replication_stores(&self) -> Option<Arc<ProjectStores>> {
        match &self.storage.state.lock().lifecycle {
            Lifecycle::Open(stores) => Some(Arc::clone(stores)),
            _ => None,
        }
    }

    pub fn is_kv_shard(&self) -> bool {
        self.storage.kv_shard.is_some()
    }

    pub fn freeze_kv_writes(
        &self,
        transition: [u8; 32],
        key: &[u8; 32],
        max_scan_bytes: u64,
        deadline: Instant,
    ) -> io::Result<kv_shard::FreezeReceipt> {
        let (Some(shard), Some(gate)) = (&self.storage.kv_shard, &self.storage.kv_writes) else {
            return Err(io::Error::other("freeze requires a KV shard"));
        };
        let lease = self
            .storage
            .lease(deadline)
            .map_err(|_| io::Error::other("KV shard could not open for final checkpoint"))?;
        gate.freeze(transition, deadline, || {
            let (data, sql) = lease.stores.plain()?;
            let checkpoint = database_engine::capture_encrypted_project_checkpoint(
                data,
                sql.store(),
                key,
                max_scan_bytes,
            )?;
            let receipt = kv_shard::FreezeReceipt::sign(
                self.id.clone(),
                shard.clone(),
                transition,
                &checkpoint,
                key,
            )?;
            let digest = receipt.body.checkpoint_sha256;
            Ok((receipt, digest))
        })
    }

    #[cfg(feature = "packed-sql")]
    pub fn has_packed_maintenance(&self) -> bool {
        self.storage.packed_sql.is_some()
    }

    #[cfg(feature = "packed-sql")]
    pub fn register_packed_worker(&self, thread: &std::thread::Thread) {
        if let Some(packed) = &self.storage.packed_sql {
            let _ = packed.worker.set(thread.clone());
        }
    }

    #[cfg(feature = "packed-sql")]
    pub fn maintain_packed_sql(&self) -> bool {
        let Some(packed) = &self.storage.packed_sql else {
            return false;
        };
        let Some(stores) = self.replication_stores() else {
            return false;
        };
        let artifact = self.storage.directory.join("sql").join(PACKED_SQL_FILE);
        let Ok((_, sql)) = stores.plain() else {
            return false;
        };
        let Err(error) = sql.rebuild_pending_packed_scan(&packed.table, &artifact, *packed.key)
        else {
            return false;
        };
        if matches!(error, SqlError::Conflict(_))
            || error
                .as_io_error()
                .is_some_and(|error| error.kind() == io::ErrorKind::WouldBlock)
        {
            return true;
        }
        eprintln!(
            "emda-server packed SQL maintenance failed for {}: {error}",
            self.id
        );
        false
    }

    pub fn reap_idle(&self, now: Instant) -> Option<Instant> {
        self.storage.reap_idle(now)
    }

    /// Operator-triggered reclaim (see `ProjectStorage::reclaim_economy_data`).
    /// One reclaim runs at a time in this server. Requests holding the
    /// stores are drained until the request deadline; once staging has
    /// begun the reclaim runs to completion even if the client leaves, and
    /// an uncertain result is reported as outcome unknown.
    fn economy_reclaim(&self, grant: u64, deadline: Instant) -> Result<Value, Failure> {
        static ACTIVE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
        let Some(max_grant) = self
            .storage
            .economy_data_bytes
            .and(self.storage.economy_reclaim_max_grant_bytes)
        else {
            return Err(Failure::InvalidOperation);
        };
        if grant > max_grant {
            return Err(Failure::Limit);
        }
        if ACTIVE
            .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
            .is_err()
        {
            return Err(Failure::Busy);
        }
        struct Release;
        impl Drop for Release {
            fn drop(&mut self) {
                ACTIVE.store(false, Ordering::Release);
            }
        }
        let _release = Release;
        // Open the project if it is closed; the lease is released at once.
        drop(self.storage.lease(deadline)?);
        match self.storage.reclaim_economy_data(grant, deadline) {
            Ok(report) => Ok(json!({
                "old_bytes": report.old_bytes,
                "new_bound_bytes": report.new_bound_bytes,
                "new_bytes": report.new_bytes,
                "live_keys": report.live_keys,
                "folded_runs": report.folded_runs,
            })),
            Err(ReclaimError::Uncertain(error)) => {
                eprintln!("economy reclaim outcome unknown: {error}");
                Err(Failure::OutcomeUnknown)
            }
            Err(ReclaimError::NotStarted(error)) => Err({
                eprintln!("economy reclaim not started: {error}");
                match error.kind() {
                    io::ErrorKind::WouldBlock => Failure::Busy,
                    io::ErrorKind::StorageFull => Failure::Limit,
                    io::ErrorKind::InvalidInput => Failure::InvalidRequest,
                    io::ErrorKind::Unsupported => Failure::InvalidOperation,
                    io::ErrorKind::TimedOut => Failure::Timeout,
                    _ => io_failure(&error),
                }
            }),
        }
    }

    /// See `ProjectStorage::close_economy_data`.
    pub fn close_economy_data(&self, limit: Duration) -> bool {
        self.storage.close_economy_data(limit)
    }

    #[cfg(test)]
    pub fn execute(&self, request: Request, deadline: Instant) -> Result<Value, Failure> {
        self.execute_reply(request, deadline)
            .map(ProjectReply::into_value)
    }

    pub fn execute_reply(
        &self,
        request: Request,
        deadline: Instant,
    ) -> Result<ProjectReply, Failure> {
        let credential = self.authenticate(&request.credential, &request.token)?;
        if Instant::now() >= deadline {
            return Err(Failure::Timeout);
        }
        credential.authorize_admin(&request.operation)?;
        let is_ping = matches!(request.operation, Operation::ProjectPing);
        let is_status = matches!(request.operation, Operation::ProjectStatus);
        let is_wake = matches!(request.operation, Operation::ProjectWake);
        let is_usage = matches!(request.operation, Operation::ProjectUsage);
        if is_status {
            return Ok(ProjectReply::Json(self.status()));
        }
        if let Operation::EconomyReclaim { grant_bytes } = request.operation {
            if request.kv_layout.is_some() {
                return Err(Failure::InvalidRequest);
            }
            return self
                .economy_reclaim(grant_bytes, deadline)
                .map(ProjectReply::Json);
        }
        if (is_ping || is_usage || is_wake) && request.kv_layout.is_some() {
            return Err(Failure::InvalidRequest);
        }
        if request.kv_layout.is_some() && self.storage.kv_shard.is_none() {
            return Err(Failure::WrongShard);
        }
        if self.storage.kv_shard.is_some()
            && !is_usage
            && !is_ping
            && !is_wake
            && !matches!(
                request.operation,
                Operation::KvGet { .. } | Operation::KvPut { .. } | Operation::KvDelete { .. }
            )
        {
            return Err(Failure::InvalidOperation);
        }
        if self.storage.economy_data_bytes.is_some() {
            match &request.operation {
                Operation::ProjectUsage
                | Operation::ProjectPing
                | Operation::ProjectWake
                | Operation::KvKeys { .. }
                | Operation::KvGetMany { .. }
                | Operation::KvPutMany { .. }
                | Operation::KvGet { .. }
                | Operation::KvPut { .. }
                | Operation::KvComparePut { .. }
                | Operation::KvCompareDelete { .. }
                | Operation::KvDelete { .. } => {}
                Operation::DocumentCreate { .. }
                | Operation::DocumentInsert { .. }
                | Operation::DocumentGet { .. }
                | Operation::DocumentReplace { .. }
                | Operation::DocumentDelete { .. }
                    if self.storage.economy_documents => {}
                Operation::Sql { .. } | Operation::SqlRead { .. }
                    if self.storage.economy_sql.is_some() => {}
                _ => return Err(Failure::InvalidOperation),
            }
        }
        let Some(_permit) = self.admission.enter() else {
            self.counters.busy.fetch_add(1, Ordering::Relaxed);
            return Err(Failure::Busy);
        };
        if self
            .rate
            .as_ref()
            .is_some_and(|rate| !rate.admit(Instant::now()))
        {
            self.counters.rate_limited.fetch_add(1, Ordering::Relaxed);
            return Err(Failure::RateLimited);
        }
        self.counters.admitted.fetch_add(1, Ordering::Relaxed);
        if is_ping {
            // All credentials may check authentication. Do not reveal roles,
            // scope, storage state, or whether a specific data key exists.
            return Ok(ProjectReply::Json(json!({"authenticated": true})));
        }
        if is_wake {
            let _lease = self.storage.lease(deadline)?;
            if Instant::now() >= deadline {
                return Err(Failure::Timeout);
            }
            return Ok(ProjectReply::Json(json!({"storage": "open"})));
        }
        if is_usage {
            let usage = self.storage.usage_identity.lock().measure(
                &self.storage,
                self.single_project,
                self.request_cpu.as_ref(),
            );
            if Instant::now() >= deadline {
                return Err(Failure::Timeout);
            }
            return serde_json::to_value(usage.map_err(|_| Failure::Unavailable)?)
                .map(ProjectReply::Json)
                .map_err(|_| Failure::Unavailable);
        }
        let _cpu_sample = self
            .request_cpu
            .as_ref()
            .and_then(request_cpu::Meter::start);
        if let Operation::Sql { statement, params } = request.operation {
            return self
                .sql(statement, params, &credential, deadline, false)
                .map(ProjectReply::Json);
        }
        if let Operation::SqlRead { statement, params } = request.operation {
            return self
                .sql(statement, params, &credential, deadline, true)
                .map(ProjectReply::Json);
        }

        let required = credential
            .authorize_data(&request.operation)?
            .expect("other operations handled before data access");
        if let Some(shard) = &self.storage.kv_shard {
            let key = match &request.operation {
                Operation::KvGet { key }
                | Operation::KvPut { key, .. }
                | Operation::KvDelete { key } => key,
                _ => unreachable!("shard admission only allows KV operations"),
            };
            if !(1..=1023).contains(&key.len()) {
                return Err(Failure::InvalidRequest);
            }
            if request.kv_layout.as_deref() != Some(shard.layout.as_str()) || !shard.contains(key) {
                return Err(Failure::WrongShard);
            }
        }
        if let Operation::KvGetMany { keys } = &request.operation {
            let encoded = encode_kv_keys(keys).map_err(|_| Failure::InvalidRequest)?;
            let mut rest = encoded.as_slice();
            let mut refs = Vec::with_capacity(keys.len());
            for key in keys {
                let (current, remaining) = rest.split_at(key.len() + 1);
                refs.push(current);
                rest = remaining;
            }
            // Two hex characters per byte plus at most 64 nulls, commas
            // and quotes fit in the 256 KiB frame, including the envelope.
            let lease = self
                .storage
                .lease_with_wait(deadline, self.storage.economy_reclaim_wait)?;
            let values = match &lease.stores.kind {
                StoreKind::Plain { data, .. } => {
                    data.get_many_bounded(&refs, protocol::MAX_BATCH_BYTES)
                }
                StoreKind::Economy(data) => data
                    .store
                    .get_many_bounded(&refs, protocol::MAX_BATCH_BYTES),
            }
            .map_err(|e| io_failure(&e))?;
            drop(lease);
            let reply = protocol::batch_reply(&values)?;
            if Instant::now() >= deadline {
                return Err(Failure::Timeout);
            }
            return Ok(reply);
        }
        if let Operation::KvKeys {
            prefix,
            after,
            limit,
        } = &request.operation
        {
            if prefix.len() > 1023
                || !(1..=128).contains(limit)
                || after
                    .as_ref()
                    .is_some_and(|key| !(1..=1023).contains(&key.len()) || !key.starts_with(prefix))
            {
                return Err(Failure::InvalidRequest);
            }
            let mut start = Vec::with_capacity(prefix.len() + 1);
            start.push(b'K');
            start.extend_from_slice(prefix.as_bytes());
            let cursor = after
                .as_deref()
                .map(kv_key)
                .transpose()
                .map_err(|_| Failure::InvalidRequest)?;
            let lease = self
                .storage
                .lease_with_wait(deadline, self.storage.economy_reclaim_wait)?;
            let page = match &lease.stores.kind {
                StoreKind::Plain { data, .. } => {
                    data.scan_keys(&start, cursor.as_deref(), limit + 1)
                }
                StoreKind::Economy(data) => {
                    data.store.scan_keys(&start, cursor.as_deref(), limit + 1)
                }
            }
            .map_err(|e| io_failure(&e))?;
            drop(lease);
            let result = kv_key_page(&page, *limit)?;
            if Instant::now() >= deadline {
                return Err(Failure::Timeout);
            }
            return Ok(ProjectReply::Json(result));
        }
        let _transaction = match &request.operation {
            Operation::KvComparePut { .. }
            | Operation::KvCompareDelete { .. }
            | Operation::DocumentCreate { .. }
            | Operation::DocumentInsert { .. }
            | Operation::DocumentGet { .. }
            | Operation::DocumentReplace { .. }
            | Operation::DocumentDelete { .. } => self
                .storage
                .economy_sql
                .as_ref()
                .map(|gate| gate.enter(false, deadline))
                .transpose()?,
            _ => None,
        };
        let _write_gate = if required == Role::Write {
            self.storage
                .kv_writes
                .as_ref()
                .map(|gate| gate.admit(deadline))
                .transpose()?
        } else {
            None
        };
        let lease = self
            .storage
            .lease_with_wait(deadline, self.storage.economy_reclaim_wait)?;
        match request.operation {
            Operation::KvPutMany { entries } => {
                // Authorization covered every key before admission. Decode the
                // entire request before handing a single batch to either store.
                let mut rows = Vec::with_capacity(entries.len());
                for entry in entries {
                    let key = kv_key(&entry.key).map_err(|_| Failure::InvalidRequest)?;
                    let value =
                        protocol::decode_put(entry.value_hex).ok_or(Failure::InvalidOperation)?;
                    rows.push((key, value));
                }
                let batch: Vec<_> = rows
                    .iter()
                    .map(|(key, value)| BatchOperation::Put { key, value })
                    .collect();
                let outcome = match &lease.stores.kind {
                    StoreKind::Plain { data, .. } => {
                        data.write_batch_detailed_until(&batch, deadline)
                    }
                    StoreKind::Economy(data) => {
                        data.store.write_batch_detailed_until(&batch, deadline)
                    }
                };
                return outcome
                    .map(|()| ProjectReply::Json(Value::Null))
                    .map_err(|failure| match failure {
                        MutationFailure::Rejected(error) => io_failure(&error),
                        MutationFailure::OutcomeUnknown(_) => Failure::OutcomeUnknown,
                        _ => Failure::Internal,
                    });
            }
            Operation::KvComparePut {
                ref key,
                ref expected_sha256,
                value_hex,
            } => {
                let value = protocol::decode_put(value_hex).ok_or(Failure::InvalidOperation)?;
                return compare_kv(
                    &lease.stores.kind,
                    key,
                    expected_sha256,
                    Some(&value),
                    deadline,
                )
                .map(ProjectReply::Json);
            }
            Operation::KvCompareDelete {
                ref key,
                ref expected_sha256,
            } => {
                return compare_kv(&lease.stores.kind, key, expected_sha256, None, deadline)
                    .map(ProjectReply::Json);
            }
            _ => {}
        }
        match &lease.stores.kind {
            StoreKind::Plain { data, .. } => execute_data(data, request.operation, deadline),
            StoreKind::Economy(economy) => match request.operation {
                op @ (Operation::KvGet { .. }
                | Operation::KvPut { .. }
                | Operation::KvDelete { .. }) => execute_economy_kv(&economy.store, op, deadline),
                op => execute_document_request(
                    DocumentDatabase::with_checkpoint_store(&economy.store),
                    op,
                    deadline,
                )
                .map(ProjectReply::Json),
            },
        }
    }

    fn status(&self) -> Value {
        let storage = match self.storage.state.lock().lifecycle {
            Lifecycle::Closed { .. } => "closed",
            Lifecycle::Transitioning | Lifecycle::Opening(_) | Lifecycle::Reclaiming(_) => {
                "transitioning"
            }
            Lifecycle::Open(_) => "open",
        };
        let request_rate = self.rate.as_ref().map(|rate| {
            json!({
                "requests_per_second": rate.policy.requests_per_second,
                "burst": rate.policy.burst,
            })
        });
        let mut result = json!({
            "storage": storage,
            "idle_timeout_ms": self.storage.idle_timeout.map(|timeout| timeout.as_millis() as u64),
            "wake_weight": self.storage.wake_weight,
            "max_in_flight": self.admission.limit,
            "in_flight": self.admission.in_flight.load(Ordering::Relaxed),
            "request_rate": request_rate,
            "data_log_bytes": self.storage.data_log_bytes,
            "sql_log_bytes": self.storage.sql_log_bytes,
            "max_volume_bytes": self.storage.volume.as_ref().map(|volume| volume.max_bytes),
            "luks2_volume_required": self.storage.volume.as_ref().is_some_and(|volume| volume.luks2_uuid.is_some()),
            "requests": {
                "admitted": self.counters.admitted.load(Ordering::Relaxed),
                "busy": self.counters.busy.load(Ordering::Relaxed),
                "rate_limited": self.counters.rate_limited.load(Ordering::Relaxed),
            },
        });
        if let Some(shard) = &self.storage.kv_shard {
            result["kv_shard"] = json!(shard);
        }
        if let Some(gate) = &self.storage.economy_sql {
            result["economy_admission"] = json!({
                "wait_ms": gate.wait.as_millis() as u64,
                "statement": gate.statement_refusals.status(),
                "transaction": gate.transaction_refusals.status(),
                "sql_storage_busy": gate.sql_storage_busy.load(Ordering::Relaxed),
            });
        }
        if let Some(gate) = &self.storage.kv_writes {
            result["kv_write_state"] = json!(gate.state());
        }
        result
    }

    fn authenticate(&self, id: &str, token: &str) -> Result<Arc<Credential>, Failure> {
        authenticate(&self.credentials.read(), &self.id, id, token).cloned()
    }

    fn sql(
        &self,
        text: String,
        params: Vec<Value>,
        credential: &Credential,
        deadline: Instant,
        read_only: bool,
    ) -> Result<Value, Failure> {
        let _permit = self
            .storage
            .economy_sql
            .as_ref()
            .map(|gate| gate.enter(true, deadline))
            .transpose()?;
        let limits = if self.storage.economy_sql.is_some() {
            economy_sql_limits()
        } else {
            sql_limits()
        };
        // A syntax hit can reuse a bound plan after this request is authorized.
        let cached = read_only
            .then(|| self.storage.cached_statement(&text))
            .flatten();
        let parsed = cached
            .is_none()
            .then(|| SqlStatement::parse_with_limits(&text, &limits))
            .transpose()
            .map_err(sql_failure)?;
        let statement = cached
            .as_ref()
            .map(|entry| &entry.parsed)
            .or(parsed.as_ref())
            .expect("a SQL statement was cached or parsed");
        let grant = credential.authorize_sql(statement, read_only)?;
        let params = params
            .into_iter()
            .map(protocol::sql_value)
            .collect::<Result<Vec<_>, _>>()?;
        let lease = self
            .storage
            .lease_with_wait(deadline, self.storage.economy_reclaim_wait)
            .inspect_err(|error| {
                if *error == Failure::Busy {
                    if let Some(gate) = &self.storage.economy_sql {
                        gate.sql_storage_busy.fetch_add(1, Ordering::Relaxed);
                    }
                }
            })?;
        // Syntax lookup happens before authorization. Only successful reads
        // earn a second chance, without taking the cache lock again.
        let mark_reuse = || {
            if let Some(entry) = &cached {
                entry.referenced.store(true, Ordering::Relaxed);
            }
        };
        let share_plans = cached.is_some()
            && statement.isolated_table().is_some()
            && credential
                .scope
                .as_ref()
                .is_none_or(|scope| scope.sql_row_filters.is_empty());
        let db = match &lease.stores.kind {
            StoreKind::Plain { sql, .. } if share_plans => sql.database(),
            StoreKind::Plain { sql, .. } => {
                SqlDatabase::with_limits(DocumentDatabase::new(sql.store()), limits)
                    .map_err(sql_failure)?
            }
            StoreKind::Economy(data) if self.storage.economy_sql.is_some() => {
                // Only reuse metadata on an authorized syntax hit. Filtered
                // and scoped reads always bind in a private cache.
                if share_plans && credential.scope.is_none() {
                    let reader = data.reader.as_ref().ok_or(Failure::InvalidOperation)?;
                    return reader
                        .read_until(statement, &params, deadline)
                        .map_err(sql_failure)
                        .and_then(protocol::sql_result)
                        .inspect(|_| mark_reuse());
                }
                SqlDatabase::with_isolated_checkpoint_store(&data.store, limits)
                    .map_err(sql_failure)?
            }
            StoreKind::Economy(_) => return Err(Failure::InvalidOperation),
        };
        let result = match grant {
            SqlGrant::Mutation(table, Some(filter)) => db.execute_filtered_mutation_until(
                table,
                statement,
                &params,
                deadline,
                &filter.column,
                &filter.equals,
            ),
            SqlGrant::Mutation(table, None) => {
                db.execute_isolated_until(table, statement, &params, deadline)
            }
            SqlGrant::Query(query) => db.execute_scoped_query_until(query, &params, deadline),
            SqlGrant::Unscoped if read_only => db.execute_read_until(statement, &params, deadline),
            SqlGrant::Unscoped => {
                db.transaction_until(deadline, |tx| tx.execute_prepared(statement, &params))
            }
        }
        .map_err(sql_failure)?;
        let response = protocol::sql_result(result)?;
        mark_reuse();
        if let Some(parsed) =
            parsed.filter(|_| read_only && text.len() <= MAX_CACHED_STATEMENT_BYTES)
        {
            lease.stores.remember_statement(text, parsed);
        }
        Ok(response)
    }
}

// A conditional edit is one read-set transaction. The snapshot predicate
// and concurrent replacements are checked before any write can be admitted.
fn compare_kv(
    stores: &StoreKind,
    key: &str,
    expected: &str,
    value: Option<&[u8]>,
    deadline: Instant,
) -> Result<Value, Failure> {
    let key = kv_key(key).map_err(|e| io_failure(&e))?;
    let expected = if expected == "missing" && value.is_some() {
        None
    } else {
        Some(decode_secret(expected).ok_or(Failure::InvalidRequest)?)
    };
    macro_rules! apply {
        ($store:expr, $mode:expr) => {
            $store.transaction_detailed($mode, Some(deadline), None, |tx| {
                let current = tx.get_sha256(&key)?;
                if current != expected {
                    return Ok(false);
                }
                match value {
                    Some(bytes) => tx.put(&key, bytes)?,
                    None => tx.delete(&key)?,
                }
                Ok(true)
            })
        };
    }
    let applied = match stores {
        StoreKind::Plain { data, .. } => apply!(data, database_engine::TransactionMode::ReadSet),
        StoreKind::Economy(data) => apply!(
            data.store,
            database_engine::CheckpointTransactionMode::ReadSet
        ),
    }
    .map_err(transaction_failure)?;
    if applied {
        Ok(Value::Null)
    } else {
        Err(Failure::Conflict)
    }
}

fn execute_data(store: &Store, op: Operation, deadline: Instant) -> Result<ProjectReply, Failure> {
    if Instant::now() >= deadline {
        return Err(Failure::Timeout);
    }
    let key_bytes = |key: &str| kv_key(key).map_err(|error| io_failure(&error));
    let mutation = match op {
        Operation::DocumentGet { collection, id } => {
            // Read schema and document at a single point without reserving
            // the whole KV and document index as a transaction snapshot.
            let value = DocumentDatabase::new(store)
                .get_with_read_set(&collection, &id)
                .map_err(|error| io_failure(&error))?;
            if Instant::now() >= deadline {
                return Err(Failure::Timeout);
            }
            return Ok(ProjectReply::Json(value.unwrap_or(Value::Null)));
        }
        Operation::KvGet { key } => {
            let value = store
                .get_bounded(&key_bytes(&key)?, protocol::MAX_KV_REPLY_BYTES)
                .map_err(|error| io_failure(&error))?;
            let reply = protocol::kv_reply(value.as_deref())?;
            if Instant::now() >= deadline {
                return Err(Failure::Timeout);
            }
            return Ok(reply);
        }
        Operation::KvPut { key, value_hex } => {
            let value = protocol::decode_put(value_hex).ok_or(Failure::InvalidOperation)?;
            store.write_point_detailed_until(
                BatchOperation::Put {
                    key: &key_bytes(&key)?,
                    value: &value,
                },
                deadline,
            )
        }
        Operation::KvDelete { key } => store.write_point_detailed_until(
            BatchOperation::Delete {
                key: &key_bytes(&key)?,
            },
            deadline,
        ),
        operation => {
            return execute_document_request(DocumentDatabase::new(store), operation, deadline)
                .map(ProjectReply::Json);
        }
    };
    mutation
        .map(|()| ProjectReply::Json(Value::Null))
        .map_err(|failure| match failure {
            MutationFailure::Rejected(error) => io_failure(&error),
            MutationFailure::OutcomeUnknown(_) => Failure::OutcomeUnknown,
            _ => Failure::Internal,
        })
}

/// KV requests against economy data. A write is admitted against the data
/// quota and its deadline under the writer gate just before it is appended;
/// only refusals before submission are retried.
fn execute_economy_kv(
    store: &CheckpointStore,
    op: Operation,
    deadline: Instant,
) -> Result<ProjectReply, Failure> {
    if Instant::now() >= deadline {
        return Err(Failure::Timeout);
    }
    let key_bytes = |key: &str| kv_key(key).map_err(|error| io_failure(&error));
    let mutation = match op {
        Operation::KvGet { key } => {
            let value = store
                .get_bounded(&key_bytes(&key)?, protocol::MAX_KV_REPLY_BYTES)
                .map_err(|error| io_failure(&error))?;
            let reply = protocol::kv_reply(value.as_deref())?;
            if Instant::now() >= deadline {
                return Err(Failure::Timeout);
            }
            return Ok(reply);
        }
        Operation::KvPut { key, value_hex } => {
            let value = protocol::decode_put(value_hex).ok_or(Failure::InvalidOperation)?;
            store.write_point_detailed_until(
                BatchOperation::Put {
                    key: &key_bytes(&key)?,
                    value: &value,
                },
                deadline,
            )
        }
        Operation::KvDelete { key } => store.write_point_detailed_until(
            BatchOperation::Delete {
                key: &key_bytes(&key)?,
            },
            deadline,
        ),
        _ => return Err(Failure::InvalidOperation),
    };
    mutation
        .map(|()| ProjectReply::Json(Value::Null))
        .map_err(|failure| match failure {
            MutationFailure::Rejected(error) if error.kind() == io::ErrorKind::TimedOut => {
                Failure::Timeout
            }
            MutationFailure::Rejected(error) => io_failure(&error),
            MutationFailure::OutcomeUnknown(_) => Failure::OutcomeUnknown,
            _ => Failure::Internal,
        })
}

/// Opens a prepared economy data store (see `prepare-economy-data`) with its
/// byte quota and maintenance worker. Plain project data is never converted.
fn open_economy_data(path: &Path, quota: u64, options: EconomyOptions) -> io::Result<EconomyData> {
    // An interrupted reclaim is resolved first; when it cannot prove which
    // generation is current the project stays closed and nothing is removed.
    // A new economy project starts with an empty data directory. Only a
    // completely empty one is prepared; anything else is opened as is or
    // refused, so existing data is never replaced or converted.
    if fs::read_dir(path)?.next().is_none() && !database_engine::reclaim_marker_exists(path)? {
        prepare_economy_store(path)?;
    }
    let recovery = database_engine::recover_delta_reclaim(path)?;
    if recovery != database_engine::ReclaimRecovery::None {
        eprintln!(
            "economy data reclaim recovery for {}: {recovery:?}",
            path.display()
        );
    }
    validate_economy_store(path)?;
    if !path.join("checkpoint.selection").is_file() {
        return Err(config_error(
            "economy data must be prepared with emda-server prepare-economy-data",
        ));
    }
    let store = if options.point_reads {
        CheckpointStore::open_managed_with_delta_point_reads(path)?
    } else {
        CheckpointStore::open_managed_with_deltas(path)?
    };
    start_economy_data(store, quota, options)
}

fn start_economy_data(
    store: CheckpointStore,
    quota: u64,
    EconomyOptions {
        block_cache_bytes,
        group_commit,
        reserve,
        inline,
        point_reads: _,
        sql,
    }: EconomyOptions,
) -> io::Result<EconomyData> {
    // Configure every newly opened or reclaimed store before reserve scans.
    if let Some(limit) = block_cache_bytes {
        store.set_checkpoint_block_cache_limit(limit)?;
    }
    let store = Arc::new(store);
    if sql {
        store.set_transaction_staging_limit(4 * 1024 * 1024)?;
        store.set_active_transaction_limit(ECONOMY_TRANSACTIONS)?;
    }
    store.set_delta_quota(Some(quota))?;
    store.set_delta_group_commit(group_commit)?;
    store.set_delta_reclaim_reserve(reserve)?;
    if reserve {
        // The measured best reserve: the fold bound and released lookups.
        // Diagnostic runs may turn either off with the probe set to "0".
        let probe = |name: &str| std::env::var_os(name).is_none_or(|value| value != "0");
        store.set_delta_reclaim_reserve_options(
            probe("EMDA_PROBE_RESERVE_FOLD_BOUND"),
            probe("EMDA_PROBE_RESERVE_LOOKUP"),
        )?;
    }
    store.set_delta_inline_values(inline)?;
    let reader = sql
        .then(|| IsolatedSqlReader::new(Arc::clone(&store), economy_sql_limits()).map(Box::new))
        .transpose()
        .map_err(io::Error::other)?;
    let worker = if std::env::var_os("EMDA_PROBE_DELTA_REPLAY").is_some_and(|v| v == "1") {
        CheckpointStore::start_delta_maintenance_worker_with_replay(&store)?
    } else {
        CheckpointStore::start_delta_maintenance_worker(&store)?
    };
    Ok(EconomyData {
        reader,
        worker: Some(worker),
        store,
    })
}

impl EconomyData {
    /// Stops and joins the worker and returns the sole store handle.
    fn into_store(mut self) -> io::Result<CheckpointStore> {
        if let Some(worker) = self.worker.take() {
            worker.stop();
        }
        let store = Arc::clone(&self.store);
        drop(self);
        Arc::try_unwrap(store)
            .map_err(|_| io::Error::new(io::ErrorKind::WouldBlock, "economy data still shared"))
    }
}

// Like `validate_project_store`, also allowing the store's private stage
// directories left by an interrupted open.
fn validate_economy_store(path: &Path) -> io::Result<()> {
    ensure_private_directory(path)?;
    for entry in fs::read_dir(path)? {
        let entry = entry?;
        let info = fs::symlink_metadata(entry.path())?;
        let owned = info.uid() == rustix::process::geteuid().as_raw();
        let stage = info.is_dir()
            && entry
                .file_name()
                .to_string_lossy()
                .starts_with(".emda-stage-");
        if !owned || !(stage || (info.is_file() && info.nlink() == 1)) {
            return Err(config_error(
                "economy data must contain regular, unlinked files",
            ));
        }
    }
    Ok(())
}

/// Prepares an empty economy data store in a new, empty, private directory.
pub(crate) fn prepare_economy_data(args: &[std::ffi::OsString]) -> io::Result<()> {
    let [directory] = args else {
        return Err(config_error(
            "usage: emda-server prepare-economy-data DATA_DIRECTORY",
        ));
    };
    prepare_economy_store(Path::new(directory))
}

/// Prepares economy data in an empty, private directory.
fn prepare_economy_store(directory: &Path) -> io::Result<()> {
    ensure_private_directory(directory)?;
    if fs::read_dir(directory)?.next().is_some() {
        return Err(config_error(
            "economy data must be prepared in an empty directory; existing data is never converted",
        ));
    }
    let directory = fs::canonicalize(directory)?;
    let store = Store::open(&directory)?;
    let initial = directory.join("initial.emda-cp");
    let digest = store.checkpoint_to(&initial)?;
    drop(store);
    CheckpointStore::open(&directory, &initial, &digest)?
        .rollover_managed(directory.join("base.emda-cp"))?;
    fs::remove_file(&initial)?;
    Ok(())
}

fn execute_document_request(
    db: DocumentDatabase<'_>,
    operation: Operation,
    deadline: Instant,
) -> Result<Value, Failure> {
    if Instant::now() >= deadline {
        return Err(Failure::Timeout);
    }
    db.transaction_detailed(
        DocumentTransactionMode::ReadSet,
        Some(deadline),
        None,
        |tx| execute_document(tx, operation),
    )
    .map_err(transaction_failure)
}

fn execute_document(tx: &mut DocumentTransaction<'_, '_>, op: Operation) -> io::Result<Value> {
    Ok(match op {
        Operation::DocumentCreate { collection, schema } => {
            tx.create_collection(&collection, schema)?;
            Value::Null
        }
        Operation::DocumentGet { collection, id } => {
            tx.get(&collection, &id)?.unwrap_or(Value::Null)
        }
        Operation::DocumentInsert {
            collection,
            id,
            document,
        } => {
            tx.insert(&collection, &id, &document)?;
            Value::Null
        }
        Operation::DocumentReplace {
            collection,
            id,
            document,
        } => {
            tx.replace(&collection, &id, &document, false)?;
            Value::Null
        }
        Operation::DocumentDelete { collection, id } => json!(tx.delete(&collection, &id)?),
        Operation::KvKeys { .. }
        | Operation::KvPutMany { .. }
        | Operation::KvGetMany { .. }
        | Operation::KvGet { .. }
        | Operation::KvPut { .. }
        | Operation::KvComparePut { .. }
        | Operation::KvCompareDelete { .. }
        | Operation::KvDelete { .. }
        | Operation::Sql { .. }
        | Operation::SqlRead { .. }
        | Operation::ProjectPing
        | Operation::ProjectWake
        | Operation::ProjectStatus
        | Operation::ProjectUsage
        | Operation::EconomyReclaim { .. } => {
            unreachable!("handled before data access")
        }
    })
}

// Reserve room for the success envelope and one maximally escaped cursor.
// Avoid reading any values, including those belonging to the lookahead key.
fn kv_key_page(page: &[Vec<u8>], limit: usize) -> Result<Value, Failure> {
    let mut remaining = protocol::MAX_FRAME - 128 - 6 * 1023;
    let mut keys = Vec::with_capacity(limit);
    for raw in page.iter().take(limit) {
        let key = raw
            .strip_prefix(b"K")
            .filter(|bytes| (1..=1023).contains(&bytes.len()))
            .and_then(|bytes| std::str::from_utf8(bytes).ok())
            .ok_or(Failure::Internal)?;
        let encoded = serde_json::to_vec(key)
            .map_err(|_| Failure::Internal)?
            .len()
            + 1;
        if encoded > remaining {
            break;
        }
        remaining -= encoded;
        keys.push(key);
    }
    let next = if page.len() > keys.len() {
        keys.last().copied()
    } else {
        None
    };
    Ok(json!({"keys": keys, "next_after": next}))
}

fn kv_key(key: &str) -> io::Result<Vec<u8>> {
    encode_kv_keys(&[key])
}

// Admission bounds batches to 64 keys. Validate byte lengths before
// allocating one buffer for all the storage keys, including their K tags.
fn encode_kv_keys(keys: &[impl AsRef<str>]) -> io::Result<Vec<u8>> {
    let mut length = 0;
    for key in keys {
        let size = key.as_ref().len();
        if !(1..=1023).contains(&size) {
            return Err(config_error("invalid KV key length"));
        }
        length += size + 1;
    }
    let mut bytes = Vec::with_capacity(length);
    for key in keys {
        bytes.push(b'K');
        bytes.extend_from_slice(key.as_ref().as_bytes());
    }
    Ok(bytes)
}

fn transaction_failure(error: TransactionFailure) -> Failure {
    match error {
        TransactionFailure::DeadlineExceeded | TransactionFailure::Cancelled => Failure::Timeout,
        TransactionFailure::OutcomeUnknown(_) => Failure::OutcomeUnknown,
        TransactionFailure::Rejected(error) | TransactionFailure::Callback(error) => {
            io_failure(&error)
        }
        _ => Failure::Internal,
    }
}

fn sql_failure(error: SqlError) -> Failure {
    match error {
        SqlError::Conflict(_) => Failure::Conflict,
        SqlError::OutcomeUnknown(_) => Failure::OutcomeUnknown,
        SqlError::Bounds(_) => Failure::Limit,
        SqlError::NoSuchTable(_) | SqlError::NoSuchColumn { .. } | SqlError::NoSuchIndex { .. } => {
            Failure::NotFound
        }
        SqlError::Io(error) => io_failure(&error),
        _ => Failure::InvalidOperation,
    }
}

fn io_failure(error: &io::Error) -> Failure {
    if is_transaction_conflict(error) {
        return Failure::Conflict;
    }
    match error.kind() {
        io::ErrorKind::TimedOut => Failure::Timeout,
        io::ErrorKind::PermissionDenied => Failure::Forbidden,
        io::ErrorKind::StorageFull | io::ErrorKind::QuotaExceeded | io::ErrorKind::OutOfMemory => {
            Failure::Limit
        }
        io::ErrorKind::Other
            if matches!(
                error.to_string().as_str(),
                "snapshot key count limit exceeded"
                    | "snapshot key byte limit exceeded"
                    | "configured log size limit would be exceeded"
                    | "configured live key limit would be exceeded"
                    | "configured live key byte limit would be exceeded"
            ) =>
        {
            Failure::Limit
        }
        io::ErrorKind::Other if error.to_string() == "aggregate snapshot limit exceeded" => {
            Failure::Busy
        }
        io::ErrorKind::WouldBlock => Failure::Busy,
        io::ErrorKind::NotFound => Failure::NotFound,
        io::ErrorKind::InvalidInput | io::ErrorKind::AlreadyExists => Failure::InvalidOperation,
        _ => Failure::Internal,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn execute_data(store: &Store, op: Operation, deadline: Instant) -> Result<Value, Failure> {
        super::execute_data(store, op, deadline).map(ProjectReply::into_value)
    }

    fn execute_economy_kv(
        store: &CheckpointStore,
        op: Operation,
        deadline: Instant,
    ) -> Result<Value, Failure> {
        super::execute_economy_kv(store, op, deadline).map(ProjectReply::into_value)
    }

    #[test]
    fn point_kv_works_when_full_index_snapshots_are_unavailable() {
        let directory = tempfile::tempdir().unwrap();
        let store = Store::open(directory.path()).unwrap();
        store.set_snapshot_budget_limits(0, 0, 0).unwrap();
        assert!(store.snapshot(1, 16).is_err());

        let deadline = Instant::now() + Duration::from_secs(5);
        let put = |key: &str| Operation::KvPut {
            key: key.into(),
            value_hex: "37".into(),
        };
        let get = |key: &str| Operation::KvGet { key: key.into() };
        assert_eq!(execute_data(&store, put("x"), deadline), Ok(Value::Null));
        assert_eq!(execute_data(&store, get("x"), deadline), Ok(json!("37")));
        assert_eq!(
            execute_data(&store, put("expired"), Instant::now()),
            Err(Failure::Timeout)
        );
        assert_eq!(
            execute_data(&store, get("expired"), deadline),
            Ok(Value::Null)
        );
        assert_eq!(
            execute_data(&store, Operation::KvDelete { key: "x".into() }, deadline),
            Ok(Value::Null)
        );
        assert_eq!(
            execute_data(&store, put("durable"), deadline),
            Ok(Value::Null)
        );
        drop(store);

        let store = Store::open(directory.path()).unwrap();
        assert_eq!(store.get(b"Kx").unwrap(), None);
        assert_eq!(store.get(b"Kexpired").unwrap(), None);
        assert_eq!(store.get(b"Kdurable").unwrap(), Some(vec![b'7']));
    }

    #[test]
    fn rate_budget_refills_without_rounding_and_caps_accumulated_credit() {
        let now = Instant::now();
        let limiter = RateLimiter::new(
            RequestRate {
                requests_per_second: 3,
                burst: 2,
            },
            now,
        );
        assert!(limiter.admit(now));
        assert!(limiter.admit(now));
        assert!(!limiter.admit(now));
        assert!(!limiter.admit(now + Duration::from_nanos(333_333_333)));
        assert!(!limiter.admit(now));
        assert!(limiter.admit(now + Duration::from_nanos(333_333_334)));
        let later = now + Duration::from_secs(10);
        assert!(limiter.admit(later));
        assert!(limiter.admit(later));
        assert!(!limiter.admit(later));
    }

    #[test]
    fn a_saturated_project_does_not_consume_another_projects_admission() {
        let directory = tempfile::tempdir().unwrap();
        fs::set_permissions(directory.path(), fs::Permissions::from_mode(0o700)).unwrap();
        let credential = |secret: u8| CredentialConfig {
            id: "client".into(),
            token_sha256: protocol::hex(&Sha256::digest([secret; 32])),
            role: Role::Read,
            scope: None,
            expires_unix_seconds: u64::MAX,
        };
        let project = |id: &str, secret| ProjectConfig {
            id: id.into(),
            max_in_flight: 1,
            request_rate: None,
            measure_request_cpu: false,
            idle_timeout_ms: None,
            wake_weight: 1,
            data_log_bytes: 4096,
            sql_log_bytes: 4096,
            max_volume_bytes: None,
            luks2_volume_uuid: None,
            store_key_file: None,
            #[cfg(feature = "packed-sql")]
            packed_sql: None,
            max_live_keys_per_store: 128,
            max_live_key_bytes_per_store: None,
            kv_shard: None,
            economy_data_bytes: None,
            economy_block_cache_bytes: None,
            economy_group_commit: None,
            economy_documents: None,
            economy_sql: None,
            economy_reclaim_max_grant_bytes: None,
            economy_admission_wait_ms: None,
            economy_reclaim_wait_ms: None,
            economy_reclaim_reserve: None,
            economy_inline_values: None,
            economy_point_reads: None,
            credentials: vec![credential(secret)],
        };
        let config = Config {
            bind: "127.0.0.1:0".parse().unwrap(),
            data_root: directory.path().to_owned(),
            tls_cert: PathBuf::new(),
            tls_key: PathBuf::new(),
            require_hybrid_kex: true,
            max_connections: 2,
            max_concurrent_wakes: 1,
            max_queued_wakes: 0,
            max_total_wake_weight: None,
            timeout_ms: 1000,
            credentials_file: None,
            credentials_poll_ms: None,
            projects: vec![project("alpha", 1), project("beta", 2)],
        };
        let hosted = config.open_projects(false).unwrap();
        let projects = &hosted.projects;
        let request = |id: &str, secret| Request {
            version: protocol::VERSION,
            project: id.into(),
            credential: "client".into(),
            token: protocol::hex(&[secret; 32]),
            kv_layout: None,
            operation: Operation::KvGet { key: "x".into() },
        };
        let deadline = Instant::now() + std::time::Duration::from_secs(5);
        let occupied = projects["alpha"].admission.enter().unwrap();
        assert_eq!(
            projects["alpha"].execute(request("alpha", 1), deadline),
            Err(Failure::Busy)
        );
        assert_eq!(
            projects["beta"].execute(request("beta", 2), deadline),
            Ok(Value::Null)
        );
        drop(occupied);
        assert_eq!(
            projects["alpha"].execute(request("alpha", 1), deadline),
            Ok(Value::Null)
        );
    }

    #[test]
    fn economy_reclaim_request_is_admin_only_bounded_single_and_leaves_others_serving() {
        let _serial = RECLAIM_SERIAL.lock();
        let directory = tempfile::tempdir().unwrap();
        fs::set_permissions(directory.path(), fs::Permissions::from_mode(0o700)).unwrap();
        // "eco" is prepared explicitly; "unapproved" (no grant configured)
        // starts empty and is prepared on first open.
        for id in ["eco", "unapproved"] {
            let project = directory.path().join(id);
            create_private_directory(&project).unwrap();
            for name in ["data", "sql"] {
                create_private_directory(&project.join(name)).unwrap();
            }
        }
        prepare_economy_data(&[directory.path().join("eco/data").into_os_string()]).unwrap();
        let credential = |id: &str, secret: u8, role: &str, scoped: bool| {
            let mut value = json!({
                "id": id,
                "token_sha256": protocol::hex(&Sha256::digest([secret; 32])),
                "role": role,
                "expires_unix_seconds": u64::MAX,
            });
            if scoped {
                value["scope"] = json!({"kv_prefixes": {"k": "write"}});
            }
            serde_json::from_value::<CredentialConfig>(value).unwrap()
        };
        let project = |id: &str, n: u8, economy: bool, grant: Option<u64>| ProjectConfig {
            id: id.into(),
            max_in_flight: 4,
            request_rate: None,
            measure_request_cpu: false,
            idle_timeout_ms: None,
            wake_weight: 1,
            data_log_bytes: 4096,
            sql_log_bytes: 4096,
            max_volume_bytes: None,
            luks2_volume_uuid: None,
            store_key_file: None,
            #[cfg(feature = "packed-sql")]
            packed_sql: None,
            max_live_keys_per_store: 128,
            max_live_key_bytes_per_store: None,
            kv_shard: None,
            economy_data_bytes: economy.then_some(64 << 20),
            economy_block_cache_bytes: None,
            economy_group_commit: None,
            economy_documents: None,
            economy_sql: None,
            economy_reclaim_max_grant_bytes: grant,
            economy_admission_wait_ms: None,
            economy_reclaim_wait_ms: None,
            economy_reclaim_reserve: None,
            economy_inline_values: None,
            economy_point_reads: None,
            credentials: vec![
                credential("owner", n + 1, "admin", false),
                credential("dataset", n + 2, "admin", true),
                credential("writer", n + 3, "write", false),
            ],
        };
        let config = Config {
            bind: "127.0.0.1:0".parse().unwrap(),
            data_root: directory.path().to_owned(),
            tls_cert: PathBuf::new(),
            tls_key: PathBuf::new(),
            require_hybrid_kex: true,
            max_connections: 8,
            max_concurrent_wakes: 2,
            max_queued_wakes: 0,
            max_total_wake_weight: None,
            timeout_ms: 10_000,
            credentials_file: None,
            credentials_poll_ms: None,
            projects: vec![
                project("eco", 0, true, Some(1 << 20)),
                project("unapproved", 10, true, None),
                project("beta", 20, false, None),
            ],
        };
        create_private_directory(&directory.path().join("beta")).unwrap();
        let hosted = config.open_projects(false).unwrap();
        let projects = &hosted.projects;
        let request = |id: &str, who: &str, secret: u8, operation: Operation| Request {
            version: protocol::VERSION,
            project: id.into(),
            credential: who.into(),
            token: protocol::hex(&[secret; 32]),
            kv_layout: None,
            operation,
        };
        let deadline = || Instant::now() + Duration::from_secs(10);
        let reclaim = |grant_bytes| Operation::EconomyReclaim { grant_bytes };
        let owner = |id: &str| match id {
            "eco" => 1,
            "unapproved" => 11,
            _ => 21,
        };
        let put = |id: &str, key: String, value: String| {
            projects[id]
                .execute(
                    request(
                        id,
                        "owner",
                        owner(id),
                        Operation::KvPut {
                            key,
                            value_hex: value,
                        },
                    ),
                    deadline(),
                )
                .unwrap();
        };
        for round in 0..3 {
            for i in 0..200 {
                put("eco", format!("k{i}"), format!("{round:02x}").repeat(32));
            }
        }
        let eco = &projects["eco"];
        assert_eq!(
            eco.execute(request("eco", "writer", 3, reclaim(0)), deadline()),
            Err(Failure::Forbidden)
        );
        assert_eq!(
            eco.execute(request("eco", "dataset", 2, reclaim(0)), deadline()),
            Err(Failure::Forbidden)
        );
        assert_eq!(
            eco.execute(request("eco", "nobody", 9, reclaim(0)), deadline()),
            Err(Failure::Unauthorized)
        );
        assert_eq!(
            projects["unapproved"]
                .execute(request("unapproved", "owner", 11, reclaim(1)), deadline()),
            Err(Failure::Limit),
            "without a configured grant the maximum is zero"
        );
        assert_eq!(
            projects["beta"].execute(request("beta", "owner", 21, reclaim(0)), deadline()),
            Err(Failure::InvalidOperation)
        );
        assert_eq!(
            eco.execute(
                request("eco", "owner", 1, reclaim((1 << 20) + 1)),
                deadline()
            ),
            Err(Failure::Limit)
        );
        // One reclaim at a time; the other project keeps serving meanwhile.
        let lease = eco.storage.lease(deadline()).unwrap();
        let report = std::thread::scope(|scope| {
            let first =
                scope.spawn(|| eco.execute(request("eco", "owner", 1, reclaim(0)), deadline()));
            let until = Instant::now() + Duration::from_secs(10);
            while !matches!(eco.storage.state.lock().lifecycle, Lifecycle::Transitioning) {
                assert!(Instant::now() < until);
                std::thread::yield_now();
            }
            assert_eq!(
                eco.execute(request("eco", "owner", 1, reclaim(0)), deadline()),
                Err(Failure::Busy)
            );
            assert_eq!(
                eco.execute(
                    request("eco", "owner", 1, Operation::KvGet { key: "k1".into() }),
                    deadline()
                ),
                Err(Failure::Busy)
            );
            put("unapproved", "other".into(), "01".into());
            drop(lease);
            first.join().unwrap()
        })
        .unwrap();
        assert!(
            report["new_bytes"].as_u64() < report["old_bytes"].as_u64(),
            "{report}"
        );
        assert_eq!(report["live_keys"], json!(200));
        // Usage still measures the exchanged data directory.
        let usage = eco
            .execute(
                request("eco", "owner", 1, Operation::ProjectUsage),
                deadline(),
            )
            .unwrap();
        assert_eq!(
            usage["economy_data"]["used_bytes"], report["new_bytes"],
            "{usage}"
        );
        for i in 0..200 {
            assert_eq!(
                eco.execute(
                    request(
                        "eco",
                        "owner",
                        1,
                        Operation::KvGet {
                            key: format!("k{i}")
                        }
                    ),
                    deadline()
                ),
                Ok(json!("02".repeat(32)))
            );
        }
        // A request deadline that passes while a lease is held: nothing is
        // staged and the project is served again.
        let lease = eco.storage.lease(deadline()).unwrap();
        assert_eq!(
            eco.execute(
                request("eco", "owner", 1, reclaim(0)),
                Instant::now() + Duration::from_millis(100)
            ),
            Err(Failure::Busy)
        );
        drop(lease);
        assert!(!directory.path().join("eco/data.reclaim").exists());
        assert!(!directory.path().join("eco/data.reclaim-stage").exists());
        put("eco", "after".into(), "05".into());
    }

    fn wait_for_wake_queue(scheduler: &AdmissionQueue, len: usize, deadline: Instant) {
        while scheduler.state.lock().queued.len() != len {
            assert!(Instant::now() < deadline, "wake did not enter the queue");
            std::thread::yield_now();
        }
    }

    #[test]
    fn wake_queue_is_bounded_and_serves_waiters_in_arrival_order() {
        use std::sync::mpsc;

        let scheduler = AdmissionQueue::new(1, 2, 1);
        let deadline = Instant::now() + Duration::from_secs(5);
        let occupied = scheduler.enter(1, deadline).unwrap();
        let (admitted, order) = mpsc::channel();
        std::thread::scope(|scope| {
            for id in [1, 2] {
                let scheduler = &scheduler;
                let admitted = &admitted;
                scope.spawn(move || {
                    let _permit = scheduler.enter(1, deadline).unwrap();
                    admitted.send(id).unwrap();
                });
                wait_for_wake_queue(scheduler, id, deadline);
            }
            assert!(matches!(scheduler.enter(1, deadline), Err(Failure::Busy)));
            drop(occupied);
            for expected in [1, 2] {
                assert_eq!(
                    order
                        .recv_timeout(deadline.saturating_duration_since(Instant::now()))
                        .unwrap(),
                    expected,
                );
            }
        });
        assert_eq!(scheduler.state.lock().running, 0);
        assert!(scheduler.state.lock().queued.is_empty());
    }

    #[test]
    fn weighted_wake_queue_reserves_budget_for_its_head() {
        let scheduler = AdmissionQueue::new(3, 2, 3);
        let deadline = Instant::now() + Duration::from_secs(5);
        let running = scheduler.enter(2, deadline).unwrap();
        let fits = scheduler.enter(1, deadline).unwrap();
        assert_eq!(scheduler.state.lock().running_weight, 3);
        drop(fits);
        std::thread::scope(|scope| {
            let heavy = scope.spawn(|| {
                let _permit = scheduler.enter(2, deadline).unwrap();
            });
            wait_for_wake_queue(&scheduler, 1, deadline);
            let light = scope.spawn(|| {
                let _permit = scheduler.enter(1, deadline).unwrap();
            });
            wait_for_wake_queue(&scheduler, 2, deadline);
            assert_eq!(scheduler.state.lock().running_weight, 2);
            assert!(matches!(scheduler.enter(1, deadline), Err(Failure::Busy)));
            drop(running);
            heavy.join().unwrap();
            light.join().unwrap();
        });
        assert_eq!(scheduler.state.lock().running_weight, 0);
    }

    fn economy_storage(project: &Path, quota: u64) -> ProjectStorage {
        ProjectStorage {
            directory: project.to_path_buf(),
            usage_identity: Mutex::new(usage::Identity::capture(project).unwrap()),
            data_log_bytes: 4096,
            sql_log_bytes: 4096,
            max_live_keys: 32,
            max_live_key_bytes: 8 << 20,
            kv_shard: None,
            kv_writes: None,
            economy_data_bytes: Some(quota),
            economy_block_cache_bytes: None,
            economy_group_commit: true,
            economy_documents: false,
            economy_sql: None,
            economy_reclaim_max_grant_bytes: Some(64 << 20),
            economy_reclaim_wait: Duration::ZERO,
            economy_reclaim_reserve: false,
            economy_inline_values: false,
            economy_point_reads: false,
            store_key: None,
            #[cfg(feature = "packed-sql")]
            packed_sql: None,
            volume: None,
            idle_timeout: None,
            idle_reaper: None,
            wake_weight: 1,
            waking: Arc::new(AdmissionQueue::new(1, 0, 1)),
            state: Mutex::new(StorageState {
                lifecycle: Lifecycle::Closed { retry_at: None },
                last_use: Instant::now(),
            }),
        }
    }

    fn economy_project() -> (tempfile::TempDir, PathBuf) {
        let directory = tempfile::tempdir().unwrap();
        fs::set_permissions(directory.path(), fs::Permissions::from_mode(0o700)).unwrap();
        let project = directory.path().join("project");
        create_private_directory(&project).unwrap();
        for name in ["data", "sql"] {
            create_private_directory(&project.join(name)).unwrap();
        }
        prepare_economy_data(&[project.join("data").into_os_string()]).unwrap();
        (directory, project)
    }

    #[test]
    fn shutdown_joins_the_active_idle_scan_and_stop_wins_over_reschedule() {
        let reaper = Arc::new(IdleReaper::default());
        let (started, scanning) = std::sync::mpsc::channel();
        let (release, paused) = std::sync::mpsc::channel();
        let limit = Duration::from_secs(5);
        let mut task = reaper
            .start(move || {
                started.send(()).unwrap();
                paused.recv_timeout(limit).unwrap();
                None
            })
            .unwrap();
        scanning.recv_timeout(limit).unwrap();
        let shutdown = std::thread::spawn(move || task.stop());
        let deadline = Instant::now() + limit;
        while *reaper.notification.lock() != IdleNotification::Stop {
            assert!(Instant::now() < deadline);
            std::thread::yield_now();
        }
        reaper.signal(IdleNotification::Reschedule);
        assert!(!shutdown.is_finished());
        release.send(()).unwrap();
        shutdown.join().unwrap().unwrap();
        assert!(scanning.recv().is_err());
    }

    #[test]
    fn ordinary_documents_survive_kv_growth_past_default_snapshot_size() {
        let data = tempfile::tempdir().unwrap();
        fs::set_permissions(data.path(), fs::Permissions::from_mode(0o700)).unwrap();
        let open = || open_project_store(data.path(), 8 << 20, 100_000, 8 << 20, None).unwrap();
        let store = open();
        let db = DocumentDatabase::new(&store);
        db.create_collection(
            "items",
            database_engine::CollectionSchema { fields: vec![] },
        )
        .unwrap();
        db.insert("items", "1", &json!({"rev": 1})).unwrap();
        let keys: Vec<_> = (0..database_engine::MAX_SNAPSHOT_KEYS)
            .map(|i| format!("K{i}"))
            .collect();
        for chunk in keys.chunks(512) {
            let ops: Vec<_> = chunk
                .iter()
                .map(|k| BatchOperation::Put {
                    key: k.as_bytes(),
                    value: b"v",
                })
                .collect();
            store.write_batch(&ops).unwrap();
        }
        let read = |store: &Store| {
            execute_data(
                store,
                Operation::DocumentGet {
                    collection: "items".into(),
                    id: "1".into(),
                },
                Instant::now() + Duration::from_secs(5),
            )
        };
        let replace = |store: &Store| {
            execute_data(
                store,
                Operation::DocumentReplace {
                    collection: "items".into(),
                    id: "1".into(),
                    document: json!({"rev": 2}),
                },
                Instant::now() + Duration::from_secs(5),
            )
        };
        assert_eq!(read(&store), Ok(json!({"rev":1})));
        assert_eq!(replace(&store), Ok(Value::Null));
        drop(store);
        let store = open();
        assert_eq!(read(&store), Ok(json!({"rev":2})));
        store.set_transaction_snapshot_limits(1, 1).unwrap();
        assert_eq!(replace(&store), Err(Failure::Limit));
        assert_eq!(read(&store), Ok(json!({"rev":2})));
    }

    #[test]
    fn encrypted_live_key_bytes_guard_admission_and_historical_replay() {
        let data = tempfile::tempdir().unwrap();
        fs::set_permissions(data.path(), fs::Permissions::from_mode(0o700)).unwrap();
        let open = |limit| open_project_store(data.path(), 1 << 20, 100, limit, Some(&[7; 32]));
        let store = open(6).unwrap();
        store.put(b"abcd", b"first").unwrap();
        store.put(b"xy", b"last").unwrap();
        let refusal = store.put(b"z", b"full").unwrap_err();
        assert_eq!(io_failure(&refusal), Failure::Limit);
        assert_eq!(
            refusal.to_string(),
            "configured live key byte limit would be exceeded"
        );
        store.delete(b"xy").unwrap();
        drop(store);
        // The log still visits a six-byte live set before the delete.
        assert!(open(5).is_err());
        let store = open(6).unwrap();
        assert_eq!(store.get(b"abcd").unwrap().unwrap(), b"first");
        assert!(store.get(b"xy").unwrap().is_none());
        assert!(store.get(b"z").unwrap().is_none());
    }

    #[test]
    fn economy_shutdown_never_reports_an_in_progress_close_as_complete() {
        let (_dir, path) = economy_project();
        let storage = economy_storage(&path, 64 << 20);
        drop(
            storage
                .lease(Instant::now() + Duration::from_secs(5))
                .unwrap(),
        );
        // Pause at the same ownership transfer as reap_idle, before worker.stop().
        let retiring = std::mem::replace(
            &mut storage.state.lock().lifecycle,
            Lifecycle::Transitioning,
        );
        assert!(matches!(retiring, Lifecycle::Open(_)));
        let transition = Transition::new(&storage);
        assert!(!storage.close_economy_data(Duration::ZERO));
        drop(retiring);
        transition.finish(Lifecycle::Closed { retry_at: None });
        assert!(storage.close_economy_data(Duration::ZERO));
    }

    #[test]
    fn economy_reclaim_drains_leases_answers_busy_and_leaves_other_projects_running() {
        let (_a_dir, a) = economy_project();
        let (_b_dir, b) = economy_project();
        let mut a = economy_storage(&a, 64 << 20);
        let reaper = Arc::new(IdleReaper::default());
        a.idle_reaper = Some(Arc::clone(&reaper));
        a.idle_timeout = Some(Duration::from_secs(2));
        let b = economy_storage(&b, 64 << 20);
        let deadline = || Instant::now() + Duration::from_secs(10);
        let kv = |storage: &ProjectStorage, op: Operation| {
            let lease = storage.lease(deadline())?;
            let StoreKind::Economy(economy) = &lease.stores.kind else {
                panic!("plain stores");
            };
            execute_economy_kv(&economy.store, op, deadline())
        };
        let put = |storage: &ProjectStorage, key: String, value: String| {
            kv(
                storage,
                Operation::KvPut {
                    key,
                    value_hex: value,
                },
            )
            .unwrap();
        };
        for round in 0..3 {
            for i in 0..400 {
                put(&a, format!("k{i}"), format!("{round:02x}").repeat(64));
            }
        }
        for i in (0..400).step_by(4) {
            kv(
                &a,
                Operation::KvDelete {
                    key: format!("k{i}"),
                },
            )
            .unwrap();
        }
        let size = |dir: &Path| -> u64 {
            fs::read_dir(dir)
                .unwrap()
                .map(|e| e.unwrap().metadata().unwrap().len())
                .sum()
        };
        let before = size(&a.directory.join("data"));
        assert_eq!(
            a.reclaim_economy_data(65 << 20, deadline())
                .unwrap_err()
                .kind(),
            io::ErrorKind::InvalidInput
        );
        // Even an already drained project must not stage if time ran out
        // before the storage lock was acquired.
        let last_use = a.state.lock().last_use;
        let expired = a.reclaim_economy_data(0, Instant::now()).unwrap_err();
        assert!(matches!(expired, ReclaimError::NotStarted(_)));
        assert_eq!(expired.kind(), io::ErrorKind::TimedOut);
        assert_eq!(a.state.lock().last_use, last_use);
        assert!(!a.directory.join("data.reclaim").exists());
        assert_eq!(size(&a.directory.join("data")), before);
        assert!(!a.directory.join("data.emda-reclaim").exists());
        assert!(matches!(a.state.lock().lifecycle, Lifecycle::Open(_)));
        // A request holding the stores past the drain deadline: nothing is
        // staged and the project is served again.
        let lease = a.lease(deadline()).unwrap();
        assert!(reaper.wait(Some(Instant::now())));
        let error = a
            .reclaim_economy_data(0, Instant::now() + Duration::from_millis(100))
            .unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::WouldBlock, "{error:?}");
        assert!(!a.directory.join("data.reclaim").exists());
        assert!(matches!(a.state.lock().lifecycle, Lifecycle::Open(_)));
        assert!(*reaper.notification.lock() == IdleNotification::Reschedule);
        assert!(reaper.wait(Some(Instant::now())));
        // Drained in time: while waiting, this project answers Busy and the
        // other project keeps serving.
        let report = std::thread::scope(|scope| {
            let reclaim = scope.spawn(|| a.reclaim_economy_data(0, deadline()));
            let until = Instant::now() + Duration::from_secs(10);
            while !matches!(a.state.lock().lifecycle, Lifecycle::Transitioning) {
                assert!(Instant::now() < until);
                std::thread::yield_now();
            }
            assert!(matches!(a.lease(deadline()), Err(Failure::Busy)));
            // A pass during reclaim leaves the reaper with no scheduled wakeup.
            assert_eq!(a.reap_idle(Instant::now()), None);
            assert!(*reaper.notification.lock() == IdleNotification::Waiting);
            put(&b, "other".into(), "01".into());
            drop(lease);
            reclaim.join().unwrap().unwrap()
        });
        assert!(*reaper.notification.lock() == IdleNotification::Reschedule);
        assert_eq!(a.reap_idle(Instant::now() + Duration::from_secs(3)), None);
        assert!(matches!(a.state.lock().lifecycle, Lifecycle::Closed { .. }));
        assert!(report.new_bytes < report.old_bytes, "{report:?}");
        assert!(size(&a.directory.join("data")) < before);
        assert!(!a.directory.join("data.reclaim").exists());
        assert!(!a.directory.join("data.emda-reclaim").exists());
        for i in 0..400 {
            let value = kv(
                &a,
                Operation::KvGet {
                    key: format!("k{i}"),
                },
            )
            .unwrap();
            if i % 4 == 0 {
                assert_eq!(value, Value::Null);
            } else {
                assert_eq!(value, json!("02".repeat(64)));
            }
        }
        put(&a, "after".into(), "05".into());
        assert_eq!(
            kv(
                &b,
                Operation::KvGet {
                    key: "other".into()
                }
            )
            .unwrap(),
            json!("01")
        );
        // Reopen after closing: the reclaimed generation serves exactly.
        a.state.lock().lifecycle = Lifecycle::Closed { retry_at: None };
        assert_eq!(
            kv(
                &a,
                Operation::KvGet {
                    key: "after".into()
                }
            )
            .unwrap(),
            json!("05")
        );
    }

    #[test]
    fn an_unprovable_economy_reclaim_keeps_the_project_closed_and_removes_nothing() {
        let (_directory, project) = economy_project();
        let storage = economy_storage(&project, 64 << 20);
        let data = fs::canonicalize(project.join("data")).unwrap();
        let sibling = data.with_file_name("data.reclaim");
        create_private_directory(&sibling).unwrap();
        fs::write(sibling.join("records.log"), b"not a log").unwrap();
        let marker = data.with_file_name("data.emda-reclaim");
        fs::write(
            &marker,
            format!(
                "EMDARCL1\nsource={}\nprevious={}\nstage={}\nnonce={}\nold={}\nnew={}\n",
                data.display(),
                sibling.display(),
                data.with_file_name("data.reclaim-stage").display(),
                "33".repeat(16),
                "11".repeat(16),
                "22".repeat(16)
            ),
        )
        .unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        assert!(storage.lease(deadline).is_err());
        assert!(matches!(
            storage.state.lock().lifecycle,
            Lifecycle::Closed { .. }
        ));
        assert!(marker.exists() && sibling.join("records.log").exists());
        assert!(data.join("records.log").exists());
    }

    #[test]
    fn economy_defaults_apply_only_to_economy_projects_and_empty_data_is_prepared() {
        let directory = tempfile::tempdir().unwrap();
        fs::set_permissions(directory.path(), fs::Permissions::from_mode(0o700)).unwrap();
        let credential = |secret: u8| CredentialConfig {
            id: "owner".into(),
            token_sha256: protocol::hex(&Sha256::digest([secret; 32])),
            role: Role::Admin,
            scope: None,
            expires_unix_seconds: u64::MAX,
        };
        let spec = |id: &str, economy: Option<u64>, secret| ProjectConfig {
            id: id.into(),
            max_in_flight: 4,
            request_rate: None,
            measure_request_cpu: false,
            idle_timeout_ms: None,
            wake_weight: 1,
            data_log_bytes: 4096,
            sql_log_bytes: 4096,
            max_volume_bytes: None,
            luks2_volume_uuid: None,
            store_key_file: None,
            #[cfg(feature = "packed-sql")]
            packed_sql: None,
            max_live_keys_per_store: 128,
            max_live_key_bytes_per_store: None,
            kv_shard: None,
            economy_data_bytes: economy,
            economy_block_cache_bytes: None,
            economy_group_commit: None,
            economy_documents: None,
            economy_sql: None,
            economy_reclaim_max_grant_bytes: None,
            economy_admission_wait_ms: None,
            economy_reclaim_wait_ms: None,
            economy_reclaim_reserve: None,
            economy_inline_values: None,
            economy_point_reads: None,
            credentials: vec![credential(secret)],
        };
        let config = |projects| Config {
            bind: "127.0.0.1:0".parse().unwrap(),
            data_root: directory.path().to_owned(),
            tls_cert: PathBuf::new(),
            tls_key: PathBuf::new(),
            require_hybrid_kex: true,
            max_connections: 8,
            max_concurrent_wakes: 2,
            max_queued_wakes: 0,
            max_total_wake_weight: None,
            timeout_ms: 10_000,
            credentials_file: None,
            credentials_poll_ms: None,
            projects,
        };
        let hosted = config(vec![spec("free", Some(64 << 20), 1), spec("paid", None, 2)])
            .open_projects(false)
            .unwrap();
        assert_eq!(hosted.projects["paid"].storage.max_live_key_bytes, 8 << 20);
        let free = &hosted.projects["free"].storage;
        let paid = &hosted.projects["paid"].storage;
        assert!(free.economy_group_commit && free.economy_reclaim_reserve);
        assert_eq!(free.economy_reclaim_max_grant_bytes, Some(0));
        assert_eq!(paid.economy_data_bytes, None);
        assert_eq!(paid.economy_reclaim_max_grant_bytes, None);
        // The new, empty economy data directory is prepared on first open
        // with every default switched on.
        let lease = free
            .lease(Instant::now() + Duration::from_secs(10))
            .unwrap();
        let StoreKind::Economy(economy) = &lease.stores.kind else {
            panic!("economy data opened as plain stores");
        };
        assert_eq!(
            economy
                .store
                .checkpoint_memory_status()
                .unwrap()
                .block_cache
                .limit_bytes,
            DEFAULT_CHECKPOINT_BLOCK_CACHE_BYTES
        );
        assert!(economy.store.delta_group_commit_status().enabled);
        assert!(economy.store.delta_quota_status().unwrap().limit == Some(64 << 20));
        drop(lease);
        // Economy settings on a project without economy data are refused.
        let mut stray = spec("paid2", None, 3);
        stray.economy_group_commit = Some(true);
        assert!(config(vec![stray]).open_projects(false).is_err());
    }

    #[test]
    fn a_non_empty_unprepared_economy_directory_is_refused_and_kept() {
        let directory = tempfile::tempdir().unwrap();
        fs::set_permissions(directory.path(), fs::Permissions::from_mode(0o700)).unwrap();
        let project = directory.path().join("project");
        create_private_directory(&project).unwrap();
        for name in ["data", "sql"] {
            create_private_directory(&project.join(name)).unwrap();
        }
        fs::write(project.join("data/records.log"), b"someone's data").unwrap();
        let storage = economy_storage(&project, 64 << 20);
        assert!(
            storage
                .lease(Instant::now() + Duration::from_secs(5))
                .is_err()
        );
        assert_eq!(
            fs::read(project.join("data/records.log")).unwrap(),
            b"someone's data"
        );
        assert_eq!(fs::read_dir(project.join("data")).unwrap().count(), 1);
    }

    #[test]
    fn economy_data_serves_kv_without_opening_sql_and_refuses_store_paths() {
        let (_directory, project) = economy_project();
        let storage = economy_storage(&project, 8 * 1024 * 1024);
        let deadline = Instant::now() + Duration::from_secs(5);
        let lease = storage.lease(deadline).unwrap();
        let StoreKind::Economy(economy) = &lease.stores.kind else {
            panic!("economy data opened as plain stores");
        };
        let put = |key: &str, value: &str| {
            execute_economy_kv(
                &economy.store,
                Operation::KvPut {
                    key: key.into(),
                    value_hex: value.into(),
                },
                deadline,
            )
        };
        put("a", "0102").unwrap();
        put("b", "03").unwrap();
        execute_economy_kv(
            &economy.store,
            Operation::KvDelete { key: "b".into() },
            deadline,
        )
        .unwrap();
        assert_eq!(
            execute_economy_kv(
                &economy.store,
                Operation::KvGet { key: "a".into() },
                deadline
            )
            .unwrap(),
            json!("0102")
        );
        assert_eq!(
            execute_economy_kv(
                &economy.store,
                Operation::KvGet { key: "b".into() },
                deadline
            )
            .unwrap(),
            Value::Null
        );
        // Plain-store paths are refused rather than served from other data.
        assert!(lease.stores.plain().is_err());
        assert!(
            !project.join("sql/records.log").exists(),
            "SQL store never opened"
        );
        drop(lease);
        // Closing the project stops the worker and releases the store.
        storage.state.lock().lifecycle = Lifecycle::Closed { retry_at: None };
        let reopened = storage.lease(deadline).unwrap();
        let StoreKind::Economy(economy) = &reopened.stores.kind else {
            panic!();
        };
        assert_eq!(
            economy.store.get(&kv_key("a").unwrap()).unwrap().unwrap(),
            vec![1, 2]
        );
    }

    #[test]
    fn economy_data_refuses_writes_beyond_its_quota_and_expired_deadlines() {
        let (_directory, project) = economy_project();
        let data = project.join("data");
        let used: u64 = fs::read_dir(&data)
            .unwrap()
            .map(|entry| entry.unwrap().metadata().unwrap().len())
            .sum();
        let storage = economy_storage(&project, used + 4096);
        let deadline = Instant::now() + Duration::from_secs(5);
        let lease = storage.lease(deadline).unwrap();
        let StoreKind::Economy(economy) = &lease.stores.kind else {
            panic!();
        };
        let value = "ab".repeat(200);
        let mut refused = None;
        for n in 0..100 {
            if let Err(failure) = execute_economy_kv(
                &economy.store,
                Operation::KvPut {
                    key: format!("k{n}"),
                    value_hex: value.clone(),
                },
                deadline,
            ) {
                refused = Some(failure);
                break;
            }
        }
        assert!(refused.is_some(), "the quota must refuse a write");
        let past = Instant::now() - Duration::from_millis(1);
        assert!(matches!(
            execute_economy_kv(
                &economy.store,
                Operation::KvDelete { key: "k0".into() },
                past
            ),
            Err(Failure::Timeout)
        ));
        // Every acknowledged write is readable.
        assert!(economy.store.get(&kv_key("k0").unwrap()).unwrap().is_some());
    }

    #[test]
    fn prepare_economy_data_refuses_existing_data() {
        let directory = tempfile::tempdir().unwrap();
        fs::set_permissions(directory.path(), fs::Permissions::from_mode(0o700)).unwrap();
        let data = directory.path().join("data");
        create_private_directory(&data).unwrap();
        Store::open(&data).unwrap().put(b"plain", b"v").unwrap();
        assert!(prepare_economy_data(&[data.clone().into_os_string()]).is_err());
        assert_eq!(
            Store::open(&data).unwrap().get(b"plain").unwrap().unwrap(),
            b"v"
        );
    }

    #[test]
    fn lease_deadline_includes_the_initial_state_lock() {
        let (_root, path) = economy_project();
        let storage = economy_storage(&path, 64 << 20);
        std::thread::scope(|scope| {
            let state = storage.state.lock();
            let (tx, rx) = std::sync::mpsc::channel();
            let shared = &storage;
            scope.spawn(move || {
                let result = shared.lease(Instant::now() + Duration::from_millis(5));
                let _ = tx.send(matches!(result, Err(Failure::Timeout)));
            });
            let timed_out = rx.recv_timeout(Duration::from_secs(3));
            assert!(matches!(state.lifecycle, Lifecycle::Closed { .. }));
            drop(state);
            assert_eq!(timed_out, Ok(true));
        });
    }

    #[test]
    fn wake_follower_cannot_use_a_later_open_or_exceed_its_budget() {
        enum Race {
            Cancelled,
            Replaced,
            Late,
        }
        let (_root, path) = economy_project();
        let storage = economy_storage(&path, 64 << 20);
        let deadline = Instant::now() + Duration::from_secs(5);
        let original = storage.open_stores(Some(deadline)).unwrap();
        let retired = Arc::downgrade(&original);
        drop(original);
        let current = storage.open_stores(Some(deadline)).unwrap();

        for race in [Race::Cancelled, Race::Replaced, Race::Late] {
            let wait = Arc::new(TransitionWait::default());
            storage.state.lock().lifecycle = Lifecycle::Opening(Arc::clone(&wait));
            std::thread::scope(|scope| {
                let follower = scope.spawn(|| storage.lease(deadline));
                while Arc::strong_count(&wait) != 3 {
                    assert!(Instant::now() < deadline);
                    std::thread::yield_now();
                }
                // Model the lifecycle observed when the notified follower
                // finally reacquires the mutex. No scheduler race is needed.
                let mut state = storage.state.lock();
                match race {
                    Race::Cancelled => {}
                    Race::Replaced => wait.published.set(retired.clone()).unwrap(),
                    Race::Late => wait.published.set(Arc::downgrade(&current)).unwrap(),
                }
                state.lifecycle = Lifecycle::Open(Arc::clone(&current));
                wait.ready.notify_all();
                if matches!(race, Race::Late) {
                    std::thread::sleep(Duration::from_millis(110));
                }
                drop(state);
                assert!(matches!(follower.join().unwrap(), Err(Failure::Busy)));
            });
            assert!(Arc::ptr_eq(
                &storage.lease(deadline).unwrap().stores,
                &current
            ));
        }
    }

    #[test]
    fn wake_admission_and_leases_bound_lifecycle_transitions() {
        let directory = tempfile::tempdir().unwrap();
        fs::set_permissions(directory.path(), fs::Permissions::from_mode(0o700)).unwrap();
        let project = directory.path().join("project");
        create_private_directory(&project).unwrap();
        for name in ["data", "sql"] {
            create_private_directory(&project.join(name)).unwrap();
        }
        let mut storage = ProjectStorage {
            directory: project.clone(),
            usage_identity: Mutex::new(usage::Identity::capture(&project).unwrap()),
            data_log_bytes: 4096,
            sql_log_bytes: 4096,
            max_live_keys: 32,
            max_live_key_bytes: 8 << 20,
            kv_shard: None,
            kv_writes: None,
            economy_data_bytes: None,
            economy_block_cache_bytes: None,
            economy_group_commit: false,
            economy_documents: false,
            economy_sql: None,
            economy_reclaim_max_grant_bytes: None,
            economy_reclaim_wait: Duration::ZERO,
            economy_reclaim_reserve: false,
            economy_inline_values: false,
            economy_point_reads: false,
            store_key: None,
            #[cfg(feature = "packed-sql")]
            packed_sql: None,
            volume: None,
            idle_timeout: Some(Duration::from_millis(100)),
            idle_reaper: Some(Arc::new(IdleReaper::default())),
            wake_weight: 1,
            waking: Arc::new(AdmissionQueue::new(1, 0, 1)),
            state: Mutex::new(StorageState {
                lifecycle: Lifecycle::Closed { retry_at: None },
                last_use: Instant::now(),
            }),
        };
        let deadline = Instant::now() + Duration::from_secs(5);
        let occupied = storage.waking.enter(1, deadline).unwrap();
        assert!(matches!(storage.lease(deadline), Err(Failure::Busy)));
        assert!(!project.join("data/store.lock").exists());
        drop(occupied);
        storage.state.lock().lifecycle = Lifecycle::Transitioning;
        let transitioning = Transition::new(&storage);
        assert!(matches!(storage.lease(deadline), Err(Failure::Busy)));
        drop(transitioning);
        let ready = Arc::new(TransitionWait::default());
        storage.state.lock().lifecycle = Lifecycle::Opening(Arc::clone(&ready));
        let opening = Transition::new(&storage);
        assert!(matches!(
            storage.lease(Instant::now() + Duration::from_millis(3)),
            Err(Failure::Timeout)
        ));
        let stores = storage.open_stores(Some(deadline)).unwrap();
        std::thread::scope(|scope| {
            let shared = &storage;
            let follower = scope.spawn(move || shared.lease(deadline));
            while Arc::strong_count(&ready) != 3 {
                assert!(Instant::now() < deadline);
                std::thread::yield_now();
            }
            opening.finish(Lifecycle::Open(Arc::clone(&stores)));
            let followed = follower.join().unwrap().unwrap();
            assert!(Arc::ptr_eq(&followed.stores, &stores));
        });
        drop(stores);
        let lease = storage.lease(deadline).unwrap();
        let sql = "SELECT id FROM items";
        let parsed = SqlStatement::parse_with_limits(sql, &SqlLimits::default()).unwrap();
        lease.stores.remember_statement(sql.to_owned(), parsed);
        let statement = storage.cached_statement(sql).unwrap();
        let second = "SELECT * FROM items";
        for text in [second, sql] {
            // Simulate completion of an already parsed duplicate after
            // another query filled the second slot.
            let fresh = SqlStatement::parse_with_limits(text, &SqlLimits::default()).unwrap();
            lease.stores.remember_statement(text.to_owned(), fresh);
        }
        assert!(storage.cached_statement(second).is_some());
        assert!(Arc::ptr_eq(
            &storage.cached_statement(sql).unwrap(),
            &statement
        ));
        let reaper = storage.idle_reaper.as_ref().unwrap();
        assert!(
            *reaper.notification.lock() == IdleNotification::Reschedule,
            "a cold wake signals the reaper"
        );
        assert!(reaper.wait(Some(Instant::now())));
        let concurrent = storage.lease(deadline).unwrap();
        assert!(Arc::ptr_eq(&lease.stores, &concurrent.stores));
        std::thread::scope(|scope| {
            for _ in 0..8 {
                let storage = &storage;
                scope.spawn(move || {
                    for _ in 0..128 {
                        assert!(storage.lease(deadline).is_ok(), "warm lease rejected");
                    }
                });
            }
        });
        let now = Instant::now() + Duration::from_secs(1);
        assert_eq!(
            storage.reap_idle(now),
            Some(now + Duration::from_millis(50))
        );
        assert!(matches!(storage.state.lock().lifecycle, Lifecycle::Open(_)));
        drop(lease);
        drop(concurrent);
        assert!(storage.reap_idle(Instant::now()).is_some());
        assert!(matches!(storage.state.lock().lifecycle, Lifecycle::Open(_)));
        assert_eq!(
            storage.reap_idle(Instant::now() + Duration::from_secs(1)),
            None
        );
        assert!(matches!(
            storage.state.lock().lifecycle,
            Lifecycle::Closed { .. }
        ));
        assert!(storage.cached_statement(sql).is_none());
        assert!(storage.cached_statement(second).is_none());
        assert_eq!(Arc::strong_count(&statement), 1);
        assert!(matches!(
            storage.lease(Instant::now()),
            Err(Failure::Timeout)
        ));
        assert!(matches!(
            storage.state.lock().lifecycle,
            Lifecycle::Closed { .. }
        ));

        storage.waking = Arc::new(AdmissionQueue::new(1, 1, 1));
        let occupied = storage.waking.enter(1, deadline).unwrap();
        assert!(matches!(
            storage.lease(Instant::now() + Duration::from_millis(10)),
            Err(Failure::Timeout)
        ));
        assert!(storage.waking.state.lock().queued.is_empty());
        assert!(matches!(
            storage.state.lock().lifecycle,
            Lifecycle::Closed { .. }
        ));
        std::thread::scope(|scope| {
            let waking = scope.spawn(|| storage.lease(deadline).map(|_| ()));
            wait_for_wake_queue(&storage.waking, 1, deadline);
            assert!(matches!(storage.lease(deadline), Err(Failure::Busy)));
            drop(occupied);
            assert!(waking.join().unwrap().is_ok());
        });
    }

    #[test]
    fn luks2_binding_accepts_only_the_configured_mapper_identity() {
        let uuid = "01234567-89ab-cdef-0123-456789abcdef";
        assert!(valid_luks2_uuid(uuid));
        assert!(!valid_luks2_uuid(&uuid.to_uppercase()));
        assert!(!valid_luks2_uuid("0123456789abcdef0123456789abcdef"));
        assert!(matches_luks2_mapper(
            "CRYPT-LUKS2-0123456789abcdef0123456789abcdef-project-test\n",
            uuid,
        ));
        for wrong in [
            "CRYPT-LUKS1-0123456789abcdef0123456789abcdef-project-test",
            "CRYPT-LUKS2-0123456789abcdef0123456789abcdef-",
            "CRYPT-LUKS2-00000000000000000000000000000000-project-test",
            "LVM-0123456789abcdef0123456789abcdef-project-test",
        ] {
            assert!(!matches_luks2_mapper(wrong, uuid));
        }
    }
}
