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

use crate::document::{DocumentDatabase, DocumentRequestUsage};
use std::collections::BTreeMap;

/// Embedded SQL entry point wrapping a [`DocumentDatabase`].
///
/// Each statement runs inside a single `DocumentDatabase` transaction
/// (`transaction_detailed` in `ReadSet` mode), propagating pre-commit conflicts
/// and unknown commit outcomes unchanged without automatic retries.
pub struct SqlDatabase<'a> {
    db: DocumentDatabase<'a>,
    limits: SqlLimits,
    cache: exec::SqlCache,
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
            limits: SqlLimits::default(),
            cache: exec::SqlCache::new(),
        }
    }

    /// Creates a SQL view over `db` with validated custom bounds.
    pub fn with_limits(db: DocumentDatabase<'a>, limits: SqlLimits) -> Result<Self, SqlError> {
        limits.validate()?;
        Ok(Self {
            db,
            limits,
            cache: exec::SqlCache::new(),
        })
    }

    /// Replaces the configured execution bounds after validating against hard maxima.
    pub fn set_limits(&mut self, limits: SqlLimits) -> Result<(), SqlError> {
        limits.validate()?;
        self.limits = limits;
        self.cache.clear_statements_and_plans();
        Ok(())
    }

    /// Returns the active execution bounds.
    pub fn limits(&self) -> &SqlLimits {
        &self.limits
    }

    /// Returns a reference to the underlying [`DocumentDatabase`].
    pub fn document_database(&self) -> &DocumentDatabase<'a> {
        &self.db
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
        if row_filter.is_some_and(|(_, _, value)| value.len() > self.limits.max_text_bytes) {
            return Err(dataset_denied());
        }
        exec::run_tx_until(
            &self.db,
            crate::DocumentTransactionMode::ReadSet,
            Some(deadline),
            |tx| {
                let restricted;
                let stmt = if let Some((table, column, value)) = row_filter {
                    let cached = catalog::load_table_cached(tx, table, self.cache.tables())?;
                    if !cached.def.columns.iter().any(|candidate| {
                        candidate.name == column
                            && matches!(candidate.col_type, value::SqlType::Text { .. })
                    }) {
                        return Err(dataset_denied());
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
