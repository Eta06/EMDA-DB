//! Explicit, schema-only context for application-provided SQL suggestion models.
use super::{
    MAX_SQL_IDENTIFIER_BYTES, SqlDatabase, SqlError, SqlQueryAccess, SqlStatement, catalog,
    dataset_denied, exec,
};
use serde::Serialize;
use std::collections::BTreeSet;

/// The context exchanged with a caller-selected suggestion provider.
#[derive(Debug, Serialize)]
#[non_exhaustive]
pub struct SqlSuggestionContext<'a> {
    /// The request supplied by the application.
    pub prompt: &'a str,
    /// Metadata for precisely the requested tables.
    pub tables: Vec<SqlSuggestionTable>,
}

/// Column names and types for one authorized table.
#[derive(Debug, Serialize)]
#[non_exhaustive]
pub struct SqlSuggestionTable {
    pub name: String,
    pub columns: Vec<SqlSuggestionColumn>,
    /// Primary key column names in key order.
    pub primary_key: Vec<String>,
}

/// A column description with no values, defaults or predicates.
#[derive(Debug, Serialize)]
#[non_exhaustive]
pub struct SqlSuggestionColumn {
    pub name: String,
    pub sql_type: &'static str,
    pub nullable: bool,
}

/// A parsed suggestion for the caller to inspect and separately authorize.
#[derive(Debug)]
#[non_exhaustive]
pub struct SqlQuerySuggestion {
    pub sql: String,
    pub statement: SqlStatement,
}

impl SqlDatabase<'_> {
    /// Calls an explicit provider with a prompt and the schema of 1 to 16
    /// caller-authorized tables. Only names, types, nullability and primary
    /// keys are exported. The provider runs after the catalog transaction
    /// ends. This method never executes the suggested query.
    ///
    /// The returned SQL must parse as a scoped standalone read or direct
    /// join over the supplied tables. Parser and scope checks do not prove
    /// that the query answers the prompt. Before running it, validate it
    /// against the current application policy and supply any parameters.
    pub fn suggest_read_query(
        &self,
        prompt: &str,
        allowed_tables: &[&str],
        provider: impl FnOnce(&SqlSuggestionContext<'_>) -> Result<String, SqlError>,
    ) -> Result<SqlQuerySuggestion, SqlError> {
        if prompt.trim().is_empty() || prompt.len() > 8192 {
            return Err(SqlError::Bounds(
                "suggestion prompt must be nonempty and at most 8192 bytes".into(),
            ));
        }
        if !(1..=16).contains(&allowed_tables.len())
            || allowed_tables
                .iter()
                .any(|name| name.is_empty() || name.len() > MAX_SQL_IDENTIFIER_BYTES)
        {
            return Err(SqlError::Bounds(
                "suggestion context requires 1 to 16 valid table names".into(),
            ));
        }
        let allowed: BTreeSet<_> = allowed_tables.iter().copied().collect();
        let tables = exec::run_tx(&self.db, |tx| {
            allowed
                .iter()
                .map(|name| {
                    let cached = catalog::load_table_cached(tx, name, self.cache.tables())?;
                    let table = &cached.def;
                    if table.name != *name {
                        return Err(dataset_denied());
                    }
                    Ok(SqlSuggestionTable {
                        name: table.name.clone(),
                        columns: table
                            .columns
                            .iter()
                            .map(|column| SqlSuggestionColumn {
                                name: column.name.clone(),
                                sql_type: column.col_type.display_name(),
                                nullable: !column.not_null,
                            })
                            .collect(),
                        primary_key: table
                            .primary_key_columns()
                            .map(|index| table.columns[index].name.clone())
                            .collect(),
                    })
                })
                .collect()
        })?;
        let sql = provider(&SqlSuggestionContext { prompt, tables })?;
        let statement = self.prepare(&sql)?;
        statement.authorize_query(|table| {
            if allowed.contains(table) {
                SqlQueryAccess::AllRows
            } else {
                SqlQueryAccess::Denied
            }
        })?;
        Ok(SqlQuerySuggestion { sql, statement })
    }
}
