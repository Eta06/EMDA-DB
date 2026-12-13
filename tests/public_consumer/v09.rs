//! Downstream source forms valid at v0.9.0. Keep matches exhaustive and
//! literals complete so additions and non_exhaustive changes require review.
use database_engine::{CollectionSchema, FieldRule, FieldType, SqlError, SqlLimits, SqlValue};

#[test]
fn schema_and_limits_literals() {
    use FieldType::*;
    let schema = CollectionSchema {
        fields: vec![FieldRule {
            path: vec!["label".into()],
            field_type: StringBytes { min: 1, max: 80 },
            required: true,
            nullable: false,
        }],
    };
    let bounds = match schema.fields[0].field_type {
        Boolean | Integer | IntegerRange { min: _, max: _ } | Number | String | Object | Array => {
            None
        }
        StringBytes { min, max } => Some((min, max)),
    };
    assert_eq!(bounds, Some((1usize, 80usize)));
    let limits = SqlLimits {
        max_sql_bytes: 1024,
        max_tokens: 128,
        max_expr_depth: 8,
        max_columns: 8,
        max_insert_rows: 4,
        max_mutation_rows: 4,
        max_select_rows: 16,
        max_sort_rows: 16,
        max_groups: 16,
        max_distinct_values: 16,
        max_visited_rows: 64,
        max_params: 16,
        max_text_bytes: 128,
        max_subquery_values: 16,
    };
    limits.validate().unwrap();
}

#[test]
fn sql_values_and_errors() {
    fn cell(value: SqlValue) -> serde_json::Value {
        match value {
            SqlValue::Null => serde_json::Value::Null,
            SqlValue::Integer(n) => n.into(),
            SqlValue::Real(n) => n.into(),
            SqlValue::Text(s) => s.into(),
            SqlValue::Boolean(b) => b.into(),
        }
    }
    fn storage_error(error: &SqlError) -> Option<&std::io::Error> {
        use SqlError::*;
        match error {
            Conflict(err) | OutcomeUnknown(err) | Io(err) => Some(err),
            Syntax {
                offset: _,
                message: _,
            }
            | Unsupported {
                feature: _,
                offset: _,
            }
            | Type(_)
            | Constraint(_)
            | NoSuchTable(_)
            | NoSuchColumn {
                table: _,
                column: _,
            }
            | NoSuchIndex { table: _, index: _ }
            | TableExists(_)
            | IndexExists(_)
            | Bounds(_)
            | ParameterCount {
                expected: _,
                actual: _,
            }
            | TransactionAborted(_) => None,
        }
    }
    assert_eq!(
        cell(SqlValue::Integer(i64::MIN)),
        serde_json::json!(i64::MIN)
    );
    let error = SqlError::OutcomeUnknown(std::io::Error::other("test"));
    assert!(std::ptr::eq(
        storage_error(&error).unwrap(),
        error.as_io_error().unwrap()
    ));
}

#[cfg(feature = "remote-client")]
#[test]
fn remote_options_operations_and_errors() {
    use database_engine::remote::{ClientOptions, Error, Operation};
    fn sql_text<'a>(request: Operation<'a>) -> Option<&'a str> {
        use Operation::*;
        match request {
            Sql {
                statement,
                params: _,
            }
            | SqlRead {
                statement,
                params: _,
            } => Some(statement),
            ProjectPing
            | ProjectStatus
            | ProjectUsage
            | ProjectWake
            | KvKeys {
                prefix: _,
                after: _,
                limit: _,
            }
            | KvGet { key: _ }
            | KvDelete { key: _ }
            | KvPut {
                key: _,
                value_hex: _,
            }
            | KvComparePut {
                key: _,
                expected_sha256: _,
                value_hex: _,
            }
            | KvCompareDelete {
                key: _,
                expected_sha256: _,
            }
            | DocumentCreate {
                collection: _,
                schema: _,
            }
            | DocumentGet {
                collection: _,
                id: _,
            }
            | DocumentDelete {
                collection: _,
                id: _,
            }
            | DocumentInsert {
                collection: _,
                id: _,
                document: _,
            }
            | DocumentReplace {
                collection: _,
                id: _,
                document: _,
            } => None,
        }
    }
    fn server_code(error: &Error) -> Option<&str> {
        match error {
            Error::Server(code) => Some(code),
            Error::Connect(_)
            | Error::InvalidInput(_)
            | Error::Limit
            | Error::ResponseUnknown(_) => None,
        }
    }
    let options = ClientOptions {
        address: "127.0.0.1:7443".parse().unwrap(),
        server_name: "localhost".into(),
        project: "example".into(),
        credential: "reader".into(),
        token: "0".repeat(64),
        timeout: std::time::Duration::from_secs(1),
    };
    let sql = "SELECT id FROM items WHERE id = ?";
    let read = Operation::sql_read(sql, &[SqlValue::Integer(1)]).unwrap();
    assert_eq!(sql_text(read), Some(sql));
    assert_eq!(
        sql_text(Operation::KvGet {
            key: &options.project
        }),
        None
    );
    assert_eq!(server_code(&Error::Server("busy".into())), Some("busy"));
}
