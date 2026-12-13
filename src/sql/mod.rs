//! Embedded SQL subset executed atomically over `DocumentDatabase`.
//!
//! This module provides a bounded, transactional SQL subset (`CREATE TABLE`,
//! `INSERT`, `SELECT`, `UPDATE`, `DELETE`) compiled onto `DocumentDatabase`.
//! It is NOT PostgreSQL- or wire-compatible. See `docs/SQL_SUBSET.md` for the
//! exact grammar, bounds, ordering guarantee, and backend behavior.

mod assistant;
mod catalog;
mod ddl;
mod exec;
mod foreign_key;
mod int_map;
mod join;
mod lexer;
#[cfg(feature = "packed-sql")]
mod packed_file;
#[cfg(feature = "packed-sql")]
pub(crate) mod packed_scan;
mod parser;
mod plan;
mod subquery;
mod transaction;
mod tuple_foreign_key;
mod value;

#[cfg(test)]
mod tests;

pub use assistant::{
    SqlQuerySuggestion, SqlSuggestionColumn, SqlSuggestionContext, SqlSuggestionTable,
};
pub use parser::{SqlStatement, SqlStatementKind};
pub use transaction::SqlTransaction;
pub use value::{
    DEFAULT_SQL_DISTINCT_VALUES, DEFAULT_SQL_GROUPS, DEFAULT_SQL_SORT_ROWS,
    DEFAULT_SQL_SUBQUERY_VALUES, DEFAULT_SQL_VISITED_ROWS, MAX_SQL_BYTES, MAX_SQL_COLUMNS,
    MAX_SQL_DISTINCT_VALUES, MAX_SQL_EXPR_DEPTH, MAX_SQL_GROUPS, MAX_SQL_IDENTIFIER_BYTES,
    MAX_SQL_INSERT_ROWS, MAX_SQL_MUTATION_ROWS, MAX_SQL_PARAMS, MAX_SQL_SELECT_ROWS,
    MAX_SQL_SORT_ROWS, MAX_SQL_SUBQUERY_DEPTH, MAX_SQL_SUBQUERY_VALUES, MAX_SQL_TEXT_BYTES,
    MAX_SQL_TEXT_PK_BYTES, MAX_SQL_TOKENS, MAX_SQL_VISITED_ROWS, SqlError, SqlLimits, SqlOutcome,
    SqlValue,
};

use crate::CheckpointStore;
use crate::document::{DocumentDatabase, DocumentRequestUsage};
use std::collections::BTreeMap;

/// Embedded SQL entry point wrapping a [`DocumentDatabase`].
///
/// Each statement runs inside a single `DocumentDatabase` transaction
/// (`transaction_detailed` in `ReadSet` mode), propagating pre-commit conflicts
/// and unknown commit outcomes unchanged without automatic retries.
pub struct SqlDatabase<'a> {
    db: DocumentDatabase<'a>,
    /// Set for an isolated view: the public document view of its store,
    /// given out in place of `db`.
    documents: Option<DocumentDatabase<'a>>,
    limits: SqlLimits,
    cache: SqlCacheHandle<'a>,
}

/// One isolated table and up to two SELECT plans per open economy store.
/// Bind both the store and the execution limits for the reader's lifetime.
#[cfg(feature = "server")]
#[doc(hidden)]
pub struct IsolatedSqlReader {
    store: std::sync::Arc<CheckpointStore>,
    limits: SqlLimits,
    cache: exec::SqlCache,
}

#[cfg(feature = "server")]
impl IsolatedSqlReader {
    pub fn new(
        store: std::sync::Arc<CheckpointStore>,
        limits: SqlLimits,
    ) -> Result<Self, SqlError> {
        limits.validate()?;
        Ok(Self {
            store,
            limits,
            cache: exec::SqlCache::single_read(),
        })
    }

    pub fn read_until(
        &self,
        stmt: &SqlStatement,
        params: &[SqlValue],
        deadline: std::time::Instant,
    ) -> Result<SqlOutcome, SqlError> {
        if stmt.kind() != SqlStatementKind::Query || stmt.isolated_table().is_none() {
            return Err(SqlError::Unsupported {
                feature: "expected an isolated SELECT".into(),
                offset: None,
            });
        }
        exec::execute_read_until(
            &DocumentDatabase::isolated_sql(&self.store),
            stmt,
            params,
            &self.limits,
            &self.cache,
            deadline,
        )
    }
}

// Keep the ordinary embedded handle allocation-free to construct.
#[allow(clippy::large_enum_variant)]
enum SqlCacheHandle<'a> {
    Owned(exec::SqlCache),
    Borrowed(&'a exec::SqlCache),
}

impl std::ops::Deref for SqlCacheHandle<'_> {
    type Target = exec::SqlCache;

    fn deref(&self) -> &Self::Target {
        match self {
            Self::Owned(cache) => cache,
            Self::Borrowed(cache) => cache,
        }
    }
}

/// Owns an open SQL store and the execution cache for a fixed set of limits.
pub struct SqlStore {
    store: crate::Store,
    limits: SqlLimits,
    cache: exec::SqlCache,
}

impl SqlStore {
    /// Takes ownership of a store and validates the limits used by its views.
    pub fn new(store: crate::Store, limits: SqlLimits) -> Result<Self, SqlError> {
        limits.validate()?;
        Ok(Self {
            store,
            limits,
            cache: exec::SqlCache::new(),
        })
    }

    /// Borrows the store and its execution cache for a SQL request.
    pub fn database(&self) -> SqlDatabase<'_> {
        SqlDatabase {
            db: DocumentDatabase::new(&self.store),
            documents: None,
            limits: self.limits,
            cache: SqlCacheHandle::Borrowed(&self.cache),
        }
    }

    /// Registers the background thread to wake when a packed rebuild is queued.
    #[cfg(feature = "packed-sql")]
    pub fn with_packed_rebuild_worker(
        mut self,
        worker: std::sync::Arc<std::sync::OnceLock<std::thread::Thread>>,
    ) -> Self {
        self.cache.packed_rebuild_worker = Some(worker);
        self
    }

    /// Queues a packed rebuild for the maintenance worker.
    #[cfg(feature = "packed-sql")]
    pub fn request_packed_rebuild(&self) {
        self.cache.request_packed_rebuild();
    }

    /// Rebuilds a queued projection outside request handling.
    ///
    /// The caller runs at most one maintenance pass at a time per store.
    #[cfg(feature = "packed-sql")]
    pub fn rebuild_pending_packed_scan(
        &self,
        table: &str,
        path: &std::path::Path,
        key: [u8; 32],
    ) -> Result<bool, SqlError> {
        if !self
            .cache
            .packed_rebuild_pending
            .swap(false, std::sync::atomic::Ordering::AcqRel)
        {
            return Ok(false);
        }
        let outcome = self
            .database()
            .enable_packed_scans_inner(table, path, key, true);
        if matches!(&outcome, Err(SqlError::Conflict(_)))
            || matches!(&outcome,
                Err(SqlError::Io(error)) if error.kind() == std::io::ErrorKind::WouldBlock
            )
        {
            // Let the worker's bounded polling interval back off retries.
            self.cache
                .packed_rebuild_pending
                .store(true, std::sync::atomic::Ordering::Release);
        }
        outcome
    }

    /// Borrows the canonical store for operations such as backup and replication.
    pub fn store(&self) -> &crate::Store {
        &self.store
    }
}

/// A nonunique index the SQL planner could use to constrain a full scan.
#[derive(Clone, Debug, PartialEq, Eq)]
#[non_exhaustive]
pub struct SqlIndexRecommendation {
    /// Catalog table name.
    pub table: String,
    /// A proposed name that is available in this table's observed catalog.
    pub name: String,
    /// Columns in the proposed index order.
    pub columns: Vec<String>,
    /// Description of the access path the proposed index enables.
    pub proposed_access: String,
}

/// One explicitly supplied query and its observed execution frequency.
pub struct SqlIndexWorkloadSample<'a> {
    pub sql: &'a str,
    pub params: &'a [SqlValue],
    /// Positive number of executions represented by this sample.
    pub executions: u64,
}

/// A secondary index recommended by multiple or frequently run samples.
#[derive(Clone, Debug, PartialEq, Eq)]
#[non_exhaustive]
pub struct SqlWorkloadIndexRecommendation {
    pub table: String,
    /// Columns in the proposed index order.
    pub columns: Vec<String>,
    /// Sum of the execution counts of samples this index was proposed for.
    pub executions: u64,
    /// Number of input samples that independently proposed this index.
    pub sample_count: usize,
}

/// The first failure while reviewing a SQL migration sequence.
#[derive(Debug)]
#[non_exhaustive]
pub struct SqlMigrationReviewError {
    /// One-based statement number, or `None` for a sequence-level failure.
    pub step: Option<usize>,
    /// Parser, migration or transaction error.
    pub error: SqlError,
}

impl std::fmt::Display for SqlMigrationReviewError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        if let Some(step) = self.step {
            write!(f, "migration step {step}: ")?;
        }
        std::fmt::Display::fmt(&self.error, f)
    }
}

impl std::error::Error for SqlMigrationReviewError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        Some(&self.error)
    }
}

/// An authorization decision for a physical table used by a scoped query.
pub enum SqlQueryAccess<'a> {
    Denied,
    AllRows,
    TextEquals { column: &'a str, value: &'a str },
}

/// A query with a table authorization decision, with no storage access yet.
pub struct ScopedSqlQuery<'stmt, 'scope> {
    statement: &'stmt SqlStatement,
    row_filter: Option<(&'stmt str, &'scope str, &'scope str)>,
}

impl SqlStatement {
    /// Authorizes a standalone SELECT or direct join before opening a store.
    /// Every stored input of a join requires full read access. A standalone
    /// SELECT can apply an equality predicate before grouping or limits.
    pub fn authorize_query<'stmt, 'scope>(
        &'stmt self,
        access: impl Fn(&str) -> SqlQueryAccess<'scope>,
    ) -> Result<ScopedSqlQuery<'stmt, 'scope>, SqlError> {
        use parser::Statement;
        let row_filter = match &self.inner {
            Statement::Select(_) => {
                let table = self.isolated_table().ok_or_else(dataset_denied)?;
                match access(table) {
                    SqlQueryAccess::Denied => return Err(dataset_denied()),
                    SqlQueryAccess::AllRows => None,
                    SqlQueryAccess::TextEquals { column, value }
                        if !column.is_empty()
                            && column.len() <= MAX_SQL_IDENTIFIER_BYTES
                            && value.len() <= MAX_SQL_TEXT_BYTES =>
                    {
                        Some((table, column, value))
                    }
                    SqlQueryAccess::TextEquals { .. } => return Err(dataset_denied()),
                }
            }
            Statement::Join(join)
                if join.stored_tables().is_some_and(|mut tables| {
                    tables.all(|table| matches!(access(table), SqlQueryAccess::AllRows))
                }) =>
            {
                None
            }
            _ => return Err(dataset_denied()),
        };
        Ok(ScopedSqlQuery {
            statement: self,
            row_filter,
        })
    }
}

fn dataset_denied() -> SqlError {
    SqlError::Io(std::io::Error::new(
        std::io::ErrorKind::PermissionDenied,
        "statement cannot be confined to the authorized SQL datasets",
    ))
}

impl<'a> SqlDatabase<'a> {
    /// Creates a SQL view over `db` with [`SqlLimits::default()`].
    pub fn new(db: DocumentDatabase<'a>) -> Self {
        Self {
            db,
            documents: None,
            limits: SqlLimits::default(),
            cache: SqlCacheHandle::Owned(exec::SqlCache::new()),
        }
    }

    /// Creates a SQL view over `db` with validated custom bounds.
    pub fn with_limits(db: DocumentDatabase<'a>, limits: SqlLimits) -> Result<Self, SqlError> {
        limits.validate()?;
        Ok(Self {
            db,
            documents: None,
            limits,
            cache: SqlCacheHandle::Owned(exec::SqlCache::new()),
        })
    }

    /// Creates a SQL view whose catalog, rows and indexes live in their own
    /// keyspace on `store`, so it can share that store with raw KV and public
    /// document collections.
    ///
    /// No public document view can read or write these tables, even through a
    /// collection with a table's name, and these statements cannot reach
    /// public collections. Tables created by [`Self::new`] on the same store
    /// are not visible here, and the reverse. [`Self::document_database`]
    /// returns the public document view, not this keyspace.
    ///
    /// The raw key/value methods of [`CheckpointStore`] bypass this, as they
    /// do for documents: a caller sharing the store must keep raw keys out of
    /// the `\0emda-sql-rows\x01` prefix.
    pub fn with_isolated_checkpoint_store(
        store: &'a CheckpointStore,
        limits: SqlLimits,
    ) -> Result<Self, SqlError> {
        limits.validate()?;
        Ok(Self {
            db: DocumentDatabase::isolated_sql(store),
            documents: Some(DocumentDatabase::with_checkpoint_store(store)),
            limits,
            cache: SqlCacheHandle::Owned(exec::SqlCache::new()),
        })
    }

    /// Replaces the configured execution bounds after validating against hard maxima.
    /// A view borrowed from a `SqlStore` gets a private cache when its limits are set.
    pub fn set_limits(&mut self, limits: SqlLimits) -> Result<(), SqlError> {
        limits.validate()?;
        self.limits = limits;
        match &self.cache {
            SqlCacheHandle::Owned(cache) => cache.clear_statements_and_plans(),
            SqlCacheHandle::Borrowed(_) => {
                self.cache = SqlCacheHandle::Owned(exec::SqlCache::new());
            }
        }
        Ok(())
    }

    /// Returns the active execution bounds.
    pub fn limits(&self) -> &SqlLimits {
        &self.limits
    }

    /// Returns a reference to the underlying [`DocumentDatabase`].
    /// An isolated view returns the public document view of its store, which
    /// does not contain the tables of this view.
    pub fn document_database(&self) -> &DocumentDatabase<'a> {
        self.documents.as_ref().unwrap_or(&self.db)
    }

    /// Parses and validates a single SQL statement without executing it.
    pub fn prepare(&self, sql: &str) -> Result<SqlStatement, SqlError> {
        parser::parse_statement(sql, &self.limits)
    }

    /// Reviews one supported `ALTER TABLE` against current data and returns
    /// the logical reads and writes its staging required. The transaction is
    /// always aborted, so no catalog, row or index changes are committed.
    /// Commit-time validation and durability costs are outside this review.
    pub fn review_migration(&self, sql: &str) -> Result<DocumentRequestUsage, SqlError> {
        let mut usage = self
            .review_migration_sequence(&[sql])
            .map_err(|failure| failure.error)?;
        Ok(usage.pop().expect("one result for one migration statement"))
    }

    /// Reviews 1 to 16 `ALTER TABLE` statements in one staging transaction.
    /// Each statement sees prior changes. The result contains cumulative usage
    /// after each step. An error identifies the failed step without publishing
    /// partial results. The transaction is always discarded.
    pub fn review_migration_sequence(
        &self,
        sql: &[&str],
    ) -> Result<Vec<DocumentRequestUsage>, SqlMigrationReviewError> {
        if !(1..=16).contains(&sql.len()) {
            return Err(SqlMigrationReviewError {
                step: None,
                error: SqlError::Bounds("migration review requires 1 to 16 statements".into()),
            });
        }
        ddl::review_alters(&self.db, sql, &self.limits, &self.cache)
    }

    /// Proposes a secondary index for a single-table `SELECT` that would
    /// otherwise scan the table. The assessment uses the supplied parameter
    /// values and reads catalog metadata only. Joins and subqueries are outside
    /// the advisor's scope. It does not estimate selectivity or build an index.
    pub fn recommend_index(
        &self,
        sql: &str,
        params: &[SqlValue],
    ) -> Result<Option<SqlIndexRecommendation>, SqlError> {
        let stmt = self.prepare(sql)?;
        exec::run_tx(&self.db, |tx| {
            exec::recommend_index(tx, &stmt, params, &self.limits, &self.cache)
        })
    }

    /// Analyzes up to 64 caller-provided samples on one catalog view. Groups
    /// identical index shapes and ranks them by total executions, then sample
    /// count, then table and column names. Counts describe frequency, not
    /// latency gains. No query results or parameters are included in the report.
    /// Any invalid or unsupported sample fails the whole review.
    pub fn recommend_workload_indexes(
        &self,
        samples: &[SqlIndexWorkloadSample<'_>],
    ) -> Result<Vec<SqlWorkloadIndexRecommendation>, SqlError> {
        if samples.len() > 64 || samples.iter().any(|sample| sample.executions == 0) {
            return Err(SqlError::Bounds(
                "index advisor accepts at most 64 samples with positive execution counts".into(),
            ));
        }
        if samples.is_empty() {
            return Ok(Vec::new());
        }
        exec::run_tx(&self.db, |tx| {
            let mut grouped = BTreeMap::<_, (u64, usize)>::new();
            for sample in samples {
                let stmt = self.prepare(sample.sql)?;
                if let Some(recommendation) =
                    exec::recommend_index(tx, &stmt, sample.params, &self.limits, &self.cache)?
                {
                    let (executions, sample_count) = grouped
                        .entry((recommendation.table, recommendation.columns))
                        .or_default();
                    *executions = executions.checked_add(sample.executions).ok_or_else(|| {
                        SqlError::Bounds("index advisor execution count overflow".into())
                    })?;
                    *sample_count += 1;
                }
            }
            let mut recommendations: Vec<_> = grouped
                .into_iter()
                .map(|((table, columns), (executions, sample_count))| {
                    SqlWorkloadIndexRecommendation {
                        table,
                        columns,
                        executions,
                        sample_count,
                    }
                })
                .collect();
            // Stable sorting preserves the map's table and column order on a tie.
            recommendations
                .sort_by_key(|item| std::cmp::Reverse((item.executions, item.sample_count)));
            Ok(recommendations)
        })
    }

    /// Enables a persistent packed scan for one numeric table on this SQL handle.
    ///
    /// The caller supplies a separate 32-byte authentication key and owns the
    /// projection path in a trusted directory. Use a different path for each
    /// store. Existing artifacts must authenticate with that key. The feature
    /// requires a witnessed plaintext ordinary store and a scalar integer
    /// primary key with non-null integer or boolean columns.
    ///
    /// Autocommit SELECTs can reuse the file. Initial verification and
    /// rollover perform synchronous I/O. A cache published by this
    /// handle is rebuildable from the committed store.
    #[cfg(feature = "packed-sql")]
    pub fn enable_packed_scans(
        &self,
        table: &str,
        path: &std::path::Path,
        key: [u8; 32],
    ) -> Result<bool, SqlError> {
        self.enable_packed_scans_inner(table, path, key, false)
    }

    #[cfg(feature = "packed-sql")]
    fn enable_packed_scans_inner(
        &self,
        table: &str,
        path: &std::path::Path,
        key: [u8; 32],
        retry_attach: bool,
    ) -> Result<bool, SqlError> {
        let path = packed_file::managed_path(path).map_err(SqlError::Io)?;
        let loaded = packed_file::load_managed(&path, &key).map_err(SqlError::Io)?;
        let tag = if let Some((binding, scan, tag)) = loaded {
            if !scan.applies_to(table) {
                return Ok(false);
            }
            let authority =
                std::sync::Arc::new(packed_file::Managed::new(path.clone(), key, Some(tag)));
            if let Some(reusable) = exec::run_tx(&self.db, |tx| {
                exec::attach_packed_file(tx, binding, scan, authority, &self.cache, None)
            })? {
                *self.cache.reusable_scan.write() = Some(reusable);
                return Ok(true);
            }
            Some(tag)
        } else {
            None
        };
        let (binding, scan) = self.capture_packed_scan(table)?;
        let authority = std::sync::Arc::new(packed_file::Managed::new(path, key, tag));
        authority.publish(&binding, &scan).map_err(SqlError::Io)?;
        let Some((binding, scan, _)) =
            packed_file::load_managed(&authority.path, &key).map_err(SqlError::Io)?
        else {
            return Ok(false);
        };
        let reusable = exec::run_tx(&self.db, |tx| {
            exec::attach_packed_file(tx, binding, scan, authority, &self.cache, None)
        })?;
        let Some(reusable) = reusable else {
            if retry_attach {
                return Err(SqlError::Io(std::io::Error::new(
                    std::io::ErrorKind::WouldBlock,
                    "published SQL projection awaits attachment",
                )));
            }
            return Ok(false);
        };
        *self.cache.reusable_scan.write() = Some(reusable);
        Ok(true)
    }

    /// Authenticates and attaches an existing packed projection without publishing a file.
    ///
    /// Returns false if the file is missing or cannot be used for the current store.
    /// With a deadline, verification checks it between bounded reads.
    #[cfg(feature = "packed-sql")]
    pub fn attach_packed_scans(
        &self,
        table: &str,
        path: &std::path::Path,
        key: [u8; 32],
        deadline: Option<std::time::Instant>,
    ) -> Result<bool, SqlError> {
        packed_file::check_deadline(deadline).map_err(SqlError::Io)?;
        let path = packed_file::managed_path(path).map_err(SqlError::Io)?;
        let Some((binding, scan, tag)) =
            packed_file::load_managed_until(&path, &key, deadline).map_err(SqlError::Io)?
        else {
            return Ok(false);
        };
        if !scan.applies_to(table) {
            return Ok(false);
        }
        let authority = std::sync::Arc::new(packed_file::Managed::new(path, key, Some(tag)));
        let scan = exec::run_tx_until(
            &self.db,
            crate::DocumentTransactionMode::ReadSet,
            deadline,
            |tx| exec::attach_packed_file(tx, binding, scan, authority, &self.cache, deadline),
        )?;
        let Some(scan) = scan else {
            return Ok(false);
        };
        *self.cache.reusable_scan.write() = Some(scan);
        Ok(true)
    }

    /// Reports the last rollover publication failure, if any.
    #[cfg(feature = "packed-sql")]
    pub fn packed_scan_publication_error(&self) -> Option<String> {
        self.cache.reusable_scan.read().as_ref()?.managed.error()
    }

    #[cfg(feature = "packed-sql")]
    fn capture_packed_scan(
        &self,
        table: &str,
    ) -> Result<
        (
            packed_file::Binding,
            std::sync::Arc<packed_scan::PackedScan>,
        ),
        SqlError,
    > {
        let unavailable = || {
            SqlError::Io(std::io::Error::new(
                std::io::ErrorKind::WouldBlock,
                "ordinary witnessed snapshot unavailable",
            ))
        };
        let snapshot = self
            .db
            .packed_projection_snapshot()
            .map_err(exec::classify_io_error)?
            .ok_or_else(unavailable)?;
        let binding = snapshot
            .inspect_projection_log(|log, end| packed_file::source_binding(log, end))
            .map_err(exec::classify_io_error)?
            .ok_or_else(unavailable)?;
        // The artifact represents this witnessed prefix. Attachment verifies
        // and applies any later committed changes.
        let view = crate::DocumentTransaction::ordinary_snapshot(&snapshot);
        let scan = exec::build_packed_scan(&view, table, &self.limits, &self.cache)?;
        snapshot.ensure_healthy().map_err(exec::classify_io_error)?;
        Ok((binding, scan))
    }

    /// Executes a previously prepared [`SqlStatement`] in one atomic transaction.
    pub fn execute_prepared(
        &self,
        stmt: &SqlStatement,
        params: &[SqlValue],
    ) -> Result<SqlOutcome, SqlError> {
        exec::execute_statement(&self.db, stmt, params, &self.limits, &self.cache, false)
    }

    /// Parses and executes a single SQL statement in one atomic transaction.
    pub fn execute(&self, sql: &str, params: &[SqlValue]) -> Result<SqlOutcome, SqlError> {
        if let Some(stmt) = self.cache.get_cached_statement(sql, &self.limits)? {
            exec::execute_statement(&self.db, &stmt, params, &self.limits, &self.cache, false)
        } else {
            let stmt = self.prepare(sql)?;
            exec::execute_statement(&self.db, &stmt, params, &self.limits, &self.cache, false)
        }
    }

    /// Runs a multi-statement serializable transaction in `DocumentTransactionMode::ReadSet`.
    ///
    /// Statements executed inside `f` share one `DocumentTransaction`, see each other's
    /// staged writes, and commit atomically only when `f` returns `Ok` without any prior
    /// poisoned statement error. Returning `Err` or unwinding on panic rolls back all
    /// staged SQL and catalog changes.
    ///
    /// Confirmed pre-commit conflicts return [`SqlError::Conflict`], uncertain commit
    /// failures return [`SqlError::OutcomeUnknown`], and exceeding the transaction-wide
    /// staged-write (`1,024` keys / `16 MiB`) or read-set limits returns [`SqlError::Bounds`].
    pub fn transaction<T>(
        &self,
        f: impl FnOnce(&mut SqlTransaction<'_>) -> Result<T, SqlError>,
    ) -> Result<T, SqlError> {
        transaction::run_sql_transaction(&self.db, &self.limits, &self.cache, f)
    }

    /// Executes a statement confined to a caller-authorized table.
    ///
    /// Supports standalone SELECT and row mutations without subqueries.
    /// A mutation is refused if foreign-key checks or actions could access
    /// another table. The catalog check and statement share one read-set
    /// transaction, so concurrent schema changes cannot invalidate the check.
    pub fn execute_isolated_until(
        &self,
        table: &str,
        stmt: &SqlStatement,
        params: &[SqlValue],
        deadline: std::time::Instant,
    ) -> Result<SqlOutcome, SqlError> {
        self.execute_isolated_with_filter_until(table, stmt, params, deadline, None)
    }

    /// Executes a local row mutation under an exact text equality policy.
    ///
    /// All uniqueness keys must include the policy column. Updates preserve
    /// that column and inserts validate every effective value before writing.
    pub fn execute_filtered_mutation_until(
        &self,
        table: &str,
        stmt: &SqlStatement,
        params: &[SqlValue],
        deadline: std::time::Instant,
        column: &str,
        value: &str,
    ) -> Result<SqlOutcome, SqlError> {
        if stmt.kind() != SqlStatementKind::DataMutation || value.len() > self.limits.max_text_bytes
        {
            return Err(dataset_denied());
        }
        self.execute_isolated_with_filter_until(
            table,
            stmt,
            params,
            deadline,
            Some((column, value)),
        )
    }

    fn execute_isolated_with_filter_until(
        &self,
        table: &str,
        stmt: &SqlStatement,
        params: &[SqlValue],
        deadline: std::time::Instant,
        filter: Option<(&str, &str)>,
    ) -> Result<SqlOutcome, SqlError> {
        if stmt.isolated_table() != Some(table) {
            return Err(dataset_denied());
        }
        exec::run_tx_until(
            &self.db,
            crate::DocumentTransactionMode::ReadSet,
            Some(deadline),
            |tx| {
                let cached = catalog::load_table_cached(tx, table, self.cache.tables())?;
                let definition = &cached.def;
                if definition.name != table
                    || (stmt.kind() == SqlStatementKind::DataMutation
                        && (!definition.foreign_keys.is_empty()
                            || !definition.tuple_foreign_keys.is_empty()
                            || !definition.referenced_by.is_empty()
                            || !definition.tuple_referenced_by.is_empty()))
                {
                    return Err(dataset_denied());
                }
                let restricted;
                let stmt = if let Some((column, value)) = filter {
                    let position = definition
                        .columns
                        .iter()
                        .position(|candidate| {
                            candidate.name == column
                                && matches!(candidate.col_type, value::SqlType::Text { .. })
                        })
                        .ok_or_else(dataset_denied)?;
                    if !definition.primary_key_columns().any(|key| key == position)
                        || definition
                            .indexes
                            .iter()
                            .any(|index| index.unique && !index.columns.contains(&position))
                    {
                        return Err(dataset_denied());
                    }
                    if matches!(&stmt.inner, parser::Statement::Insert(_)) {
                        return exec::execute_filtered_insert_in_tx(
                            tx,
                            stmt,
                            params,
                            &self.limits,
                            &self.cache,
                            (column, value),
                        );
                    }
                    restricted = stmt
                        .with_text_row_filter(column, value)
                        .ok_or_else(dataset_denied)?;
                    &restricted
                } else {
                    stmt
                };
                exec::execute_statement_in_tx(tx, stmt, params, &self.limits, &self.cache, false)
            },
        )
    }

    /// Executes an authorized query. The catalog and optional row predicate
    /// share a read-set transaction with the statement.
    pub fn execute_scoped_query_until(
        &self,
        query: ScopedSqlQuery<'_, '_>,
        params: &[SqlValue],
        deadline: std::time::Instant,
    ) -> Result<SqlOutcome, SqlError> {
        let ScopedSqlQuery {
            statement: stmt,
            row_filter,
        } = query;
        let Some((table, column, value)) = row_filter else {
            return self.execute_read_until(stmt, params, deadline);
        };
        if value.len() > self.limits.max_text_bytes {
            return Err(dataset_denied());
        }
        exec::run_tx_until(
            &self.db,
            crate::DocumentTransactionMode::ReadSet,
            Some(deadline),
            |tx| {
                let cached = catalog::load_table_cached(tx, table, self.cache.tables())?;
                if !cached.def.columns.iter().any(|candidate| {
                    candidate.name == column
                        && matches!(candidate.col_type, value::SqlType::Text { .. })
                }) {
                    return Err(dataset_denied());
                }
                let restricted = stmt
                    .with_text_row_filter(column, value)
                    .ok_or_else(dataset_denied)?;
                exec::execute_filtered_select(
                    tx,
                    &restricted,
                    params,
                    &self.limits,
                    &self.cache,
                    &cached,
                )
            },
        )
    }

    /// Executes a read-only statement with a cooperative deadline.
    ///
    /// The packed path can apply a bounded, verified change set in memory.
    /// If a refresh requires rebuilding the projection, the query uses canonical rows.
    pub fn execute_read_until(
        &self,
        stmt: &SqlStatement,
        params: &[SqlValue],
        deadline: std::time::Instant,
    ) -> Result<SqlOutcome, SqlError> {
        if stmt.kind() != SqlStatementKind::Query {
            return Err(SqlError::Unsupported {
                feature: "mutation in a read-only SQL request".into(),
                offset: None,
            });
        }
        exec::execute_read_until(&self.db, stmt, params, &self.limits, &self.cache, deadline)
    }

    /// Runs a serializable SQL transaction with a cooperative deadline.
    /// Expiry detected before commit is reported as a timed-out I/O error.
    /// Any uncertain commit still returns [`SqlError::OutcomeUnknown`].
    pub fn transaction_until<T>(
        &self,
        deadline: std::time::Instant,
        f: impl FnOnce(&mut SqlTransaction<'_>) -> Result<T, SqlError>,
    ) -> Result<T, SqlError> {
        transaction::run_sql_transaction_until(
            &self.db,
            &self.limits,
            &self.cache,
            Some(deadline),
            f,
        )
    }

    /// Runs [`Self::transaction`] up to `max_attempts` times, retrying **only** confirmed
    /// pre-commit conflicts ([`SqlError::Conflict`]).
    ///
    /// Never retries [`SqlError::OutcomeUnknown`] or non-conflict errors. Because `f` may
    /// execute multiple times before committing, callers must ensure `f` has no unrolled-back
    /// external side effects.
    pub fn transaction_with_retry<T>(
        &self,
        max_attempts: usize,
        f: impl FnMut(&mut SqlTransaction<'_>) -> Result<T, SqlError>,
    ) -> Result<T, SqlError> {
        transaction::run_sql_transaction_with_retry(
            &self.db,
            &self.limits,
            &self.cache,
            max_attempts,
            f,
        )
    }

    #[doc(hidden)]
    pub fn execute_force_full_scan_for_test(
        &self,
        sql: &str,
        params: &[SqlValue],
    ) -> Result<SqlOutcome, SqlError> {
        let stmt = self.prepare(sql)?;
        exec::execute_statement(&self.db, &stmt, params, &self.limits, &self.cache, true)
    }
}

#[cfg(all(test, feature = "packed-sql"))]
mod packed_refresh_tests {
    use super::*;
    use crate::Store;

    #[test]
    fn packed_snapshot_can_publish_after_its_rows_change_and_attach_the_tail() {
        let root = tempfile::tempdir().unwrap();
        let store = Store::open(root.path().join("store")).unwrap();
        let db = SqlDatabase::new(DocumentDatabase::new(&store));
        db.execute(
            "CREATE TABLE events (id INTEGER PRIMARY KEY, n INTEGER NOT NULL)",
            &[],
        )
        .unwrap();
        db.execute("INSERT INTO events VALUES (1,10),(2,20)", &[])
            .unwrap();
        let snapshot = db.db.packed_projection_snapshot().unwrap().unwrap();
        let binding = snapshot
            .inspect_projection_log(|log, end| packed_file::source_binding(log, end))
            .unwrap()
            .unwrap();

        db.execute("UPDATE events SET n=11 WHERE id=1", &[])
            .unwrap();
        db.execute("DELETE FROM events WHERE id=2", &[]).unwrap();
        db.execute("INSERT INTO events VALUES (3,30)", &[]).unwrap();

        let view = crate::DocumentTransaction::ordinary_snapshot(&snapshot);
        let scan = exec::build_packed_scan(&view, "events", &db.limits, &db.cache).unwrap();
        let path = root.path().join("events.pack");
        let key = [51; 32];
        packed_file::publish_managed(&path, &key, None, &binding, &scan).unwrap();
        assert!(db.attach_packed_scans("events", &path, key, None).unwrap());
        assert_eq!(
            db.cache
                .reusable_scan
                .read()
                .as_ref()
                .unwrap()
                .updates
                .len(),
            3
        );
        assert_eq!(sum(&db, "n"), 41);
        db.execute("ALTER TABLE events RENAME COLUMN n TO amount", &[])
            .unwrap();
        let reopened = SqlDatabase::new(DocumentDatabase::new(&store));
        assert!(
            !reopened
                .attach_packed_scans("events", &path, key, None)
                .unwrap()
        );
        assert_eq!(sum(&reopened, "amount"), 41);
    }

    #[test]
    fn timed_packed_refresh_drops_oversized_overlay_without_publication() {
        use std::time::{Duration, Instant};

        let root = tempfile::tempdir().unwrap();
        let path = root.path().join("events.pack");
        let (woke, signal) = std::sync::mpsc::channel();
        let worker = std::thread::spawn(move || {
            let wait = Duration::from_secs(30);
            let started = Instant::now();
            std::thread::park_timeout(wait);
            if started.elapsed() < wait {
                let _ = woke.send(());
            }
        });
        let store = SqlStore::new(
            Store::open(root.path().join("store")).unwrap(),
            SqlLimits::default(),
        )
        .unwrap()
        .with_packed_rebuild_worker(std::sync::Arc::new(std::sync::OnceLock::from(
            worker.thread().clone(),
        )));
        let db = store.database();
        db.execute(
            "CREATE TABLE events (id INTEGER PRIMARY KEY, n INTEGER NOT NULL)",
            &[],
        )
        .unwrap();
        for start in (0..1025).step_by(200) {
            let rows = (start..(start + 200).min(1025))
                .map(|id| format!("({id},1)"))
                .collect::<Vec<_>>()
                .join(",");
            db.execute(&format!("INSERT INTO events VALUES {rows}"), &[])
                .unwrap();
        }
        assert!(db.enable_packed_scans("events", &path, [51; 32]).unwrap());
        let artifact = std::fs::read(&path).unwrap();
        let query = db.prepare("SELECT SUM(n) FROM events").unwrap();
        let read = |expected| {
            let outcome = db
                .execute_read_until(&query, &[], Instant::now() + Duration::from_secs(5))
                .unwrap();
            let SqlOutcome::Rows { rows, .. } = outcome else {
                panic!("expected aggregate");
            };
            assert_eq!(rows, vec![vec![SqlValue::Integer(expected)]]);
        };
        db.execute("UPDATE events SET n=2 WHERE id<1024", &[])
            .unwrap();
        assert!(matches!(
            db.execute_read_until(&query, &[], Instant::now()),
            Err(SqlError::Io(error)) if error.kind() == std::io::ErrorKind::TimedOut
        ));
        read(2049);
        assert_eq!(
            db.cache
                .reusable_scan
                .read()
                .as_ref()
                .unwrap()
                .updates
                .len(),
            1024
        );
        db.execute("UPDATE events SET n=3 WHERE id=1024", &[])
            .unwrap();
        read(2051);
        let notified = signal.recv_timeout(Duration::from_secs(5));
        worker.thread().unpark();
        worker.join().unwrap();
        notified.unwrap();
        assert!(db.cache.reusable_scan.read().is_none());
        assert_eq!(std::fs::read(&path).unwrap(), artifact);

        let lock = std::fs::File::open(root.path().join("events.pack.lock")).unwrap();
        fs2::FileExt::lock_exclusive(&lock).unwrap();
        assert!(matches!(
            store.rebuild_pending_packed_scan("events", &path, [51; 32]),
            Err(SqlError::Io(error)) if error.kind() == std::io::ErrorKind::WouldBlock
        ));
        drop(lock);
        assert!(
            store
                .rebuild_pending_packed_scan("events", &path, [51; 32])
                .unwrap()
        );
        assert_ne!(std::fs::read(&path).unwrap(), artifact);
        assert!(
            db.cache
                .reusable_scan
                .read()
                .as_ref()
                .unwrap()
                .updates
                .is_empty()
        );
        read(2051);
        assert!(
            !store
                .rebuild_pending_packed_scan("events", &path, [51; 32])
                .unwrap()
        );
    }

    #[test]
    fn readers_overlapping_atomic_writes_get_complete_snapshots_or_conflict() {
        let root = tempfile::tempdir().unwrap();
        let store = Store::open(root.path().join("store")).unwrap();
        let db = SqlDatabase::new(DocumentDatabase::new(&store));
        db.execute(
            "CREATE TABLE events (id INTEGER PRIMARY KEY, n INTEGER NOT NULL)",
            &[],
        )
        .unwrap();
        let rows = (0..64)
            .map(|id| format!("({id},0)"))
            .collect::<Vec<_>>()
            .join(",");
        db.execute(&format!("INSERT INTO events VALUES {rows}"), &[])
            .unwrap();
        assert!(
            db.enable_packed_scans("events", &root.path().join("events.pack"), [51; 32])
                .unwrap()
        );
        let query = db.prepare("SELECT SUM(n) FROM events").unwrap();
        let write = db.prepare("UPDATE events SET n=?").unwrap();

        for round in 0..12 {
            let begin = std::sync::Barrier::new(5);
            std::thread::scope(|scope| {
                for _ in 0..4 {
                    scope.spawn(|| {
                        begin.wait();
                        match db.execute_prepared(&query, &[]) {
                            Ok(SqlOutcome::Rows { rows, .. }) => {
                                let [SqlValue::Integer(total)] = rows[0].as_slice() else {
                                    panic!("expected integer aggregate");
                                };
                                assert!(*total == 64 * round || *total == 64 * (round + 1));
                            }
                            Err(SqlError::Conflict(_)) => {}
                            other => panic!("unexpected read result: {other:?}"),
                        }
                    });
                }
                begin.wait();
                assert_eq!(
                    db.execute_prepared(&write, &[SqlValue::Integer(round + 1)])
                        .unwrap(),
                    SqlOutcome::Updated { rows: 64 },
                );
            });
            assert_eq!(sum(&db, "n"), 64 * (round + 1));
        }
    }

    #[test]
    fn packed_filter_matches_canonical_rows_after_insert_update_and_delete() {
        let root = tempfile::tempdir().unwrap();
        let store = Store::open(root.path().join("store")).unwrap();
        let db = SqlDatabase::new(DocumentDatabase::new(&store));
        let canonical = SqlDatabase::new(DocumentDatabase::new(&store));
        db.execute(
            "CREATE TABLE events (unused BOOLEAN NOT NULL, id INTEGER PRIMARY KEY, n INTEGER NOT NULL, active BOOLEAN NOT NULL)",
            &[],
        )
        .unwrap();
        db.execute(
            "INSERT INTO events VALUES (TRUE,-2,512,TRUE), (FALSE,0,511,TRUE), (TRUE,1,600,FALSE)",
            &[],
        )
        .unwrap();
        assert!(
            db.enable_packed_scans("events", &root.path().join("events.pack"), [51; 32])
                .unwrap()
        );

        let filter = "SELECT COUNT(*), SUM(n) FROM events WHERE n >= ? AND active = TRUE";
        let statement = db.prepare(filter).unwrap();
        let params = [SqlValue::Integer(512)];
        for mutation in [
            "INSERT INTO events VALUES (FALSE,-3,700,TRUE)",
            "UPDATE events SET active=TRUE WHERE id=1",
            "DELETE FROM events WHERE id=-2",
        ] {
            canonical.execute(mutation, &[]).unwrap();
            assert_eq!(
                db.execute_prepared(&statement, &params).unwrap(),
                canonical.execute(filter, &params).unwrap(),
            );
            assert_eq!(
                db.execute("SELECT * FROM events ORDER BY id", &[]).unwrap(),
                canonical
                    .execute("SELECT * FROM events ORDER BY id", &[])
                    .unwrap(),
            );
        }
    }

    #[test]
    fn rollover_merges_inserted_and_deleted_keys_in_primary_key_order() {
        let root = tempfile::tempdir().unwrap();
        let source = root.path().join("store");
        let projection = root.path().join("events.pack");
        let store = Store::open(&source).unwrap();
        let db = SqlDatabase::new(DocumentDatabase::new(&store));
        let canonical = SqlDatabase::new(DocumentDatabase::new(&store));
        db.execute(
            "CREATE TABLE events (id INTEGER PRIMARY KEY, n INTEGER NOT NULL)",
            &[],
        )
        .unwrap();
        for start in (0..1024).step_by(128) {
            let rows = (start..start + 128)
                .map(|id| format!("({id},1)"))
                .collect::<Vec<_>>()
                .join(",");
            db.execute(&format!("INSERT INTO events VALUES {rows}"), &[])
                .unwrap();
        }
        assert!(
            db.enable_packed_scans("events", &projection, [51; 32])
                .unwrap()
        );
        let first = std::fs::read(&projection).unwrap();
        canonical
            .execute("UPDATE events SET n=2 WHERE id<1023", &[])
            .unwrap();
        assert_eq!(sum(&db, "n"), 2047);
        canonical
            .execute("DELETE FROM events WHERE id=0", &[])
            .unwrap();
        canonical
            .execute("INSERT INTO events VALUES (-1,9),(1024,10)", &[])
            .unwrap();
        let query = "SELECT id,n FROM events ORDER BY id";
        let expected = canonical.execute(query, &[]).unwrap();
        assert_eq!(db.execute(query, &[]).unwrap(), expected);
        let updated = std::fs::read(&projection).unwrap();
        assert_ne!(first, updated);
        drop(canonical);
        drop(db);
        drop(store);

        let store = Store::open(&source).unwrap();
        let db = SqlDatabase::new(DocumentDatabase::new(&store));
        assert!(
            db.enable_packed_scans("events", &projection, [51; 32])
                .unwrap()
        );
        assert_eq!(db.execute(query, &[]).unwrap(), expected);
        assert_eq!(std::fs::read(&projection).unwrap(), updated);
    }

    #[cfg(feature = "encrypted-backup")]
    #[test]
    fn encrypted_store_cannot_publish_a_plaintext_projection() {
        let root = tempfile::tempdir().unwrap();
        let store = Store::open_encrypted_with_limits(
            root.path().join("store"),
            &[41; 32],
            Default::default(),
        )
        .unwrap();
        let db = SqlDatabase::new(DocumentDatabase::new(&store));
        db.execute(
            "CREATE TABLE events (id INTEGER PRIMARY KEY, n INTEGER NOT NULL)",
            &[],
        )
        .unwrap();
        db.execute("INSERT INTO events VALUES (1,17)", &[]).unwrap();
        let projection = root.path().join("events.pack");
        assert!(matches!(
            db.enable_packed_scans("events", &projection, [51; 32]),
            Err(SqlError::Io(error)) if error.kind() == std::io::ErrorKind::InvalidInput
        ));
        assert!(!projection.exists());
        assert!(!root.path().join("events.pack.lock").exists());
        assert_eq!(sum(&db, "n"), 17);
    }

    #[test]
    fn managed_rollover_survives_reopen_and_reuses_the_new_authenticated_file() {
        let root = tempfile::tempdir().unwrap();
        let source = root.path().join("store");
        let path = root.path().join("events.pack");
        let key = [51; 32];
        let bytes = {
            let store = Store::open(&source).unwrap();
            let db = SqlDatabase::new(DocumentDatabase::new(&store));
            db.execute(
                "CREATE TABLE events (id INTEGER PRIMARY KEY, n INTEGER NOT NULL)",
                &[],
            )
            .unwrap();
            for start in (0..1026).step_by(200) {
                let rows = (start..(start + 200).min(1026))
                    .map(|id| format!("({id},1)"))
                    .collect::<Vec<_>>()
                    .join(",");
                db.execute(&format!("INSERT INTO events VALUES {rows}"), &[])
                    .unwrap();
            }
            assert!(db.enable_packed_scans("events", &path, key).unwrap());
            let initial = std::fs::read(&path).unwrap();
            db.execute("UPDATE events SET n=2 WHERE id<1024", &[])
                .unwrap();
            assert_eq!(sum(&db, "n"), 2050);
            db.execute("UPDATE events SET n=3 WHERE id=1024", &[])
                .unwrap();
            assert_eq!(sum(&db, "n"), 2052);
            assert!(db.packed_scan_publication_error().is_none());
            let updated = std::fs::read(&path).unwrap();
            assert_ne!(updated, initial);
            db.execute("UPDATE events SET n=4 WHERE id=1025", &[])
                .unwrap();
            updated
        };
        let child = std::process::Command::new(std::env::current_exe().unwrap())
            .args([
                "--exact",
                "sql::packed_refresh_tests::managed_startup_child",
                "--nocapture",
            ])
            .env("EMDA_MANAGED_STARTUP_ROOT", root.path())
            .output()
            .unwrap();
        assert!(
            child.status.success(),
            "{}
{}",
            String::from_utf8_lossy(&child.stdout),
            String::from_utf8_lossy(&child.stderr)
        );
        assert!(String::from_utf8_lossy(&child.stdout).contains("managed SQL projection attached"));
        assert_eq!(std::fs::read(&path).unwrap(), bytes);
        let store = Store::open(&source).unwrap();
        let db = SqlDatabase::new(DocumentDatabase::new(&store));
        assert!(db.enable_packed_scans("events", &path, key).unwrap());
        assert_eq!(sum(&db, "n"), 2055);
        assert_eq!(std::fs::read(&path).unwrap(), bytes);

        let lock = std::fs::File::open(root.path().join("events.pack.lock")).unwrap();
        fs2::FileExt::lock_exclusive(&lock).unwrap();
        db.execute("UPDATE events SET n=3 WHERE id<1024", &[])
            .unwrap();
        assert_eq!(sum(&db, "n"), 3079);
        assert!(db.packed_scan_publication_error().is_some());
        assert_eq!(std::fs::read(&path).unwrap(), bytes);
    }

    #[test]
    fn managed_startup_child() {
        let Some(root) = std::env::var_os("EMDA_MANAGED_STARTUP_ROOT") else {
            return;
        };
        let root = std::path::PathBuf::from(root);
        let store = Store::open(root.join("store")).unwrap();
        let db = SqlDatabase::new(DocumentDatabase::new(&store));
        assert!(
            db.enable_packed_scans("events", &root.join("events.pack"), [51; 32])
                .unwrap()
        );
        assert_eq!(sum(&db, "n"), 2055);
        println!("managed SQL projection attached");
    }

    fn sum(db: &SqlDatabase<'_>, field: &str) -> i64 {
        let SqlOutcome::Rows { rows, .. } = db
            .execute(&format!("SELECT SUM({field}) FROM events"), &[])
            .unwrap()
        else {
            panic!("expected rows")
        };
        let [SqlValue::Integer(value)] = rows[0].as_slice() else {
            panic!("expected integer")
        };
        *value
    }
}
