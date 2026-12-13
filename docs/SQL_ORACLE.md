# Python TLS SQL Oracle Suite (`sdk/python/test_sql_oracle.py`)

`sdk/python/test_sql_oracle.py` is a deterministic real-TLS integration suite that
runs identical SQL workloads in lockstep against three independent targets:

1. An **ordinary** `emda-server` project over hybrid TLS 1.3 (`X25519MLKEM768` + `TLS_AES_256_GCM_SHA384`).
2. An opt-in **`economy_sql: true`** `emda-server` project over the same hybrid TLS 1.3 transport.
3. Python's standard-library **`sqlite3`** (`:memory:` with `PRAGMA foreign_keys = ON`) as an independent reference oracle.

The suite exercises the public Python SDK (`emda_db.Client`, `Session`, `sql`, `sql_read`,
document APIs, KV APIs, `project_status`, `project_usage`, and admin `economy_reclaim`)
using the same server-harness conventions as `sdk/python/test_emda_db.py`.

## Running the suite

Build `emda-server` with the server and packed-SQL features and run the suite with Python 3.15:

```sh
cargo build --locked --features server,packed-sql --bin emda-server
cd sdk/python
EMDA_SERVER=/path/to/emda-server python3.15 -m unittest -v test_sql_oracle.py
```

If `EMDA_SERVER` is omitted, the suite defaults to `target/debug/emda-server`.

## What is verified

1. **`test_deterministic_crud_updates_sort_grouping_and_alter_match_sqlite`**
   - Deterministic PRNG-seeded (`0xE3DA_0001`) CRUD over scalar-PK and composite-PK tables with
     single/composite `UNIQUE` constraints, multiple `NULL`s, UTF-8 text, fractional `REAL` values
     (including `-0.0`/`0.0`), `BOOLEAN` columns, and column `DEFAULT`s.
   - Point, filtered, subquery-`SET`, scalar-PK-move, and composite-PK-move `UPDATE`s, plus
     failed-update rollback checks and `DELETE`s (including `IN (SELECT ...)`).
   - 80 deterministic `SELECT` queries combining 3VL predicates (`NOT`, `AND`, `OR`, `IS [NOT] NULL`),
     `IN` / `NOT IN`, correlated `EXISTS`, 1–3 `ORDER BY` keys with `ASC`/`DESC` and
     `NULLS FIRST`/`NULLS LAST`, and `LIMIT`/`OFFSET` pagination (via both `sql_read` and `sql`).
   - Ungrouped, single-column, multi-column, and empty-input `GROUP BY` / `HAVING` queries with
     `COUNT(*)`, `COUNT(col)`, `COUNT(DISTINCT col)`, `SUM`, `AVG`, `MIN`, `MAX`, alias sorting,
     and aggregate `ORDER BY`.
   - `ALTER TABLE` (`ADD COLUMN`, `RENAME COLUMN`, `DROP COLUMN`, `RENAME TO`).

2. **`test_joins_ctes_and_recursive_queries_match_sqlite`**
   - `INNER`, `LEFT [OUTER]`, `RIGHT [OUTER]`, and `FULL [OUTER]` joins, 3-way join chains,
     `ON` vs `WHERE` null-extension filtering, exact numeric `INTEGER = REAL` join keys,
     grouped/ungrouped aggregates over joins with `HAVING` and `LIMIT`/`OFFSET`, derived tables,
     non-recursive `WITH` CTEs, and `WITH RECURSIVE` hierarchy traversal—before and after mutations.

3. **`test_constraints_and_referential_actions_match_sqlite`**
   - Accept/reject parity and atomic rollback across scalar/composite `PRIMARY KEY`, single/composite
     `UNIQUE` (including multiple `NULL`s and slot reuse after `UPDATE` to `NULL` or `DELETE`),
     `NOT NULL`, `DEFAULT`, column/table `CHECK` (with 3VL `NULL` pass), multi-row `INSERT`
     atomicity, and `FOREIGN KEY` actions (`RESTRICT`, `ON DELETE CASCADE`, `ON DELETE SET NULL`,
     `ON UPDATE CASCADE`, `ON UPDATE SET NULL`, `CHECK` blocking `ON DELETE SET NULL`, composite
     FKs with partial-`NULL` exemption, and self-referencing FKs).
   - Explicit verification of EMDA-DB strictness and server boundaries outside SQLite parity
     (`VARCHAR(n)` overflow, strict column typing, `sql_read` mutation rejection, single-tx
     server rejection of `CREATE INDEX` / `DROP TABLE`, and `economy_sql` `max_text_bytes = 512`).

4. **`test_same_name_isolation_reclaim_idle_wake_and_restart_exact_oracle`**
   - Co-located SQL tables (`accounts`, `ledger`), identically named Document collections
     (`accounts`, `ledger`), and identically named / encoded-PK-lookalike KV keys
     (`accounts`, `ledger`, `1`, `i:8000000000000001`) on both `ordinary` and
     `economy` (`economy_sql: true, economy_documents: true`).
   - Exact SQL oracle + Document/KV isolation checks across:
     baseline churn -> grant-0 `economy_reclaim` -> `idle_timeout_ms` close & wake ->
     clean restart #1 -> post-restart cascading mutations -> second `economy_reclaim` ->
     clean restart #2 -> opt-in `economy_sql: false` / `true` restart toggle.
   - Verifies `economy/sql/records.log` is never created.

   - The test shuts down the server, backs up the economy store with
     `encrypted-backup`, verifies the archive and moves the original directory
     aside. It restores the witnessed log, runs `rebuild-economy-data`, checks
     all three models, writes a new table and checks persistence on restart.

5. **`test_text_pk_3vl_scoped_filters_and_interleaved_reclaim_fuzz`**
   - `economy_sql: true` with `economy_documents: false` (documents rejected, SQL + KV active).
   - `TEXT` primary keys with UTF-8 byte-order sorting, ranges, and PK moves; exact 64-bit
     `INTEGER` vs `REAL` comparisons (`(1 << 53) + 1` vs `float(1 << 53)`).
   - 3VL `IN` / `NOT IN` against empty sets and `NULL`-containing sets.
   - Scoped credentials with `sql_row_filters` (`allow_writes: true`) on both `ordinary` and
     `economy_sql` matched against `sqlite3` `WHERE tenant = 't1'`.
   - `EXPLAIN SELECT` shape check and a 50-step deterministic interleaved mutation/query state
     machine (`0xE3DA_0055`) spanning mid-run `economy_reclaim` and process restarts.

6. **`test_point_reads_mixed_reclaim_wake_restart_and_restore`**
   - Repeats the same-name lifecycle with inline values, a zero block cache
     and `economy_point_reads`. Reopens the reclaimed files with the option
     removed, then reapplies it when restoring and rebuilding. Both readers
     use the current binary. Older binary compatibility is tested separately.

## Normalization rules & documented semantic boundaries

- **Strict cell-type comparison**: `None`, `bool`, `int`, `float` (finite, `1e-12` tolerance),
  and `str` are compared with exact type checks so Python's `True == 1` never masks type bugs.
  SQLite's integer `0`/`1` values are converted to `bool` only for explicitly annotated boolean
  result columns.
- **Tie-breaking**: EMDA-DB deterministically breaks `ORDER BY` ties by ascending primary key
  (and orders un-ordered `GROUP BY` ascending `NULLS FIRST`). SQLite oracle queries append the
  documented tie-breaker when comparing ordered outputs, while `ordinary` and `economy_sql` are
  always compared verbatim without extra tie-breakers.
- **SQLite vs EMDA-DB differences**:
  - SQLite `INTEGER PRIMARY KEY` auto-generates rowids on `NULL` instead of rejecting `NULL`;
    scalar `NULL` PK rejection is verified directly on `ordinary` and `economy_sql`.
  - SQLite dynamic typing does not enforce `VARCHAR(n)` lengths or strict column types; these are
    verified directly on `ordinary` and `economy_sql`.
- **TLS server SQL boundaries**:
  - `emda-server` executes non-read-only SQL statements inside a single transaction
    (`db.transaction_until`), so online multi-transaction DDL (`CREATE INDEX`, `DROP INDEX`,
    `DROP TABLE`) returns `invalid_operation` over TLS for both `ordinary` and `economy_sql`.
    `UNIQUE` constraints declared in `CREATE TABLE` and `ALTER TABLE` (`ADD`/`DROP`/`RENAME
    COLUMN`, `RENAME TO`) are supported over TLS.
  - Non-aggregate `AS` aliases on join select items and table aliases on single-table `FROM`
    clauses (including single-table subqueries) are outside the documented subset in
    [SQL_SUBSET.md](SQL_SUBSET.md).
  - `economy_sql` enforces tighter per-statement bounds than `ordinary` (for example,
    `max_insert_rows = 32`, `max_mutation_rows = 32`, `max_select_rows = 64`,
    `max_visited_rows = 512`, `max_text_bytes = 512`, and single-statement concurrency).
