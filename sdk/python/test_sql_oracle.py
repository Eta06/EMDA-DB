"""Deterministic real-TLS SQL oracle integration suite against Python sqlite3.

Compares opt-in ``economy_sql: true`` and ordinary EMDA-DB projects over real
hybrid TLS 1.3 (``X25519MLKEM768`` + ``TLS_AES_256_GCM_SHA384``) against Python
``sqlite3`` as an independent reference oracle.

Coverage:
- Deterministic CRUD, scalar/composite primary-key updates, filtered updates,
  subqueries, 3VL predicates, multi-key sorting with NULLS FIRST/LAST,
  LIMIT/OFFSET pagination, GROUP BY / HAVING aggregates, and ALTER TABLE.
- INNER, LEFT, RIGHT, and FULL OUTER joins, multi-table join chains, grouped
  joins, derived tables, CTEs, and WITH RECURSIVE queries.
- Constraints and referential actions: scalar/composite PRIMARY KEY, single and
  composite UNIQUE (including multiple NULLs), NOT NULL, DEFAULT, CHECK,
  multi-row atomicity, and FOREIGN KEY (NO ACTION/RESTRICT, CASCADE, SET NULL,
  composite and self-referencing).
- Same-named SQL table / Document collection / KV key isolation, grant-0
  ``economy_reclaim``, idle-close/wake, and process restart exact comparison.
"""

from contextlib import ExitStack
import hashlib
import json
import math
import os
from pathlib import Path
import random
import sqlite3
import subprocess
import tempfile
import time
import unittest

from emda_db import Client, ServerError
from test_emda_db import ready_port


def _default_binary():
    return Path(__file__).resolve().parents[2] / "target/debug/emda-server"


def _sqlite_param(value):
    if isinstance(value, bool):
        return 1 if value else 0
    return value


def _normalize_sqlite_cell(value, is_bool):
    if value is None:
        return None
    if is_bool:
        if type(value) is not int or value not in (0, 1):
            raise AssertionError(f"expected sqlite boolean 0/1, got {value!r}")
        return bool(value)
    return value


def _assert_cell_equal(testcase, left, right, context):
    if left is None or right is None:
        testcase.assertIs(left, right, f"NULL mismatch ({context}): {left!r} != {right!r}")
        return
    if type(left) is bool or type(right) is bool:
        testcase.assertIs(
            type(left),
            type(right),
            f"boolean type mismatch ({context}): {left!r} ({type(left).__name__}) != {right!r} ({type(right).__name__})",
        )
        testcase.assertEqual(left, right, f"boolean value mismatch ({context})")
        return
    if type(left) is int and type(right) is int:
        testcase.assertEqual(left, right, f"integer mismatch ({context})")
        return
    if type(left) is float and type(right) is float:
        testcase.assertTrue(
            math.isfinite(left) and math.isfinite(right),
            f"non-finite float ({context}): {left!r} vs {right!r}",
        )
        testcase.assertTrue(
            math.isclose(left, right, rel_tol=1e-12, abs_tol=1e-12),
            f"float mismatch ({context}): {left!r} != {right!r}",
        )
        return
    if type(left) is str and type(right) is str:
        testcase.assertEqual(left, right, f"text mismatch ({context})")
        return
    testcase.fail(
        f"cell type mismatch ({context}): {left!r} ({type(left).__name__}) != {right!r} ({type(right).__name__})"
    )


def _assert_rows_equal(testcase, actual_rows, expected_rows, context):
    testcase.assertEqual(
        len(actual_rows),
        len(expected_rows),
        f"row count mismatch ({context}):\n  actual={actual_rows!r}\n  expected={expected_rows!r}",
    )
    for row_index, (actual_row, expected_row) in enumerate(zip(actual_rows, expected_rows)):
        testcase.assertEqual(
            len(actual_row),
            len(expected_row),
            f"column count mismatch at row {row_index} ({context})",
        )
        for col_index, (actual_cell, expected_cell) in enumerate(zip(actual_row, expected_row)):
            _assert_cell_equal(
                testcase,
                actual_cell,
                expected_cell,
                f"{context} row={row_index} col={col_index}",
            )


def _sort_key(row):
    """Total order key for multiset comparisons when order is unspecified."""
    key = []
    for cell in row:
        if cell is None:
            key.append((0, 0))
        elif type(cell) is bool:
            key.append((1, int(cell)))
        elif type(cell) is int:
            key.append((2, cell))
        elif type(cell) is float:
            key.append((3, 0.0 if cell == 0.0 else cell))
        elif type(cell) is str:
            key.append((4, cell.encode("utf-8")))
        else:
            raise AssertionError(f"unsupported cell type: {cell!r}")
    return tuple(key)


class _OracleCluster:
    """Manages one real TLS emda-server (ordinary + economy_sql) and one sqlite3 oracle."""

    def __init__(self, testcase, *, idle_timeout_ms=None, economy_documents=True, scoped_scope=None,
                 point_reads=False):
        self._testcase = testcase
        self._idle_timeout_ms = idle_timeout_ms
        self._economy_documents = economy_documents
        self._point_reads = point_reads
        self._scoped_scope = scoped_scope
        self._stack = ExitStack()
        self.root = None
        self.data_root = None
        self.cert = None
        self.key = None
        self.config_path = None
        self.binary = os.environ.get("EMDA_SERVER", _default_binary())
        self.tokens = {
            ("ordinary", "operator"): "41" * 32,
            ("ordinary", "scoped"): "42" * 32,
            ("economy", "operator"): "51" * 32,
            ("economy", "scoped"): "52" * 32,
        }
        self.process = None
        self.port = None
        self.sqlite = None
        self.ord_client = None
        self.eco_client = None
        self.ord_session = None
        self.eco_session = None

    def __enter__(self):
        scratch = self._stack.enter_context(tempfile.TemporaryDirectory(prefix="emda-sql-oracle-"))
        self.root = Path(scratch)
        self.data_root = self.root / "projects"
        self.data_root.mkdir(mode=0o700)
        tls_config = self.root / "tls.cnf"
        tls_config.write_text(
            "[req]\ndistinguished_name=dn\nprompt=no\nx509_extensions=extensions\n"
            "[dn]\nCN=localhost\n[extensions]\nsubjectAltName=DNS:localhost\n"
            "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
            "extendedKeyUsage=serverAuth\n"
        )
        self.cert = self.root / "cert.pem"
        self.key = self.root / "key.pem"
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                "-config", tls_config, "-keyout", self.key, "-out", self.cert,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )

        def cred(cred_id, role, secret, scope=None):
            entry = {
                "id": cred_id,
                "role": role,
                "expires_unix_seconds": 4102444800,
                "token_sha256": hashlib.sha256(bytes.fromhex(secret)).hexdigest(),
            }
            if scope is not None:
                entry["scope"] = scope
            return entry

        ord_creds = [cred("operator", "admin", self.tokens[("ordinary", "operator")])]
        eco_creds = [cred("operator", "admin", self.tokens[("economy", "operator")])]
        if self._scoped_scope is not None:
            ord_creds.append(cred("scoped", "write", self.tokens[("ordinary", "scoped")], self._scoped_scope))
            eco_creds.append(cred("scoped", "write", self.tokens[("economy", "scoped")], self._scoped_scope))

        ordinary_project = {
            "id": "ordinary",
            "max_in_flight": 16,
            "max_live_keys_per_store": 4096,
            "data_log_bytes": 4 * 1024 * 1024,
            "sql_log_bytes": 4 * 1024 * 1024,
            "credentials": ord_creds,
        }
        economy_project = {
            "id": "economy",
            "max_in_flight": 16,
            "max_live_keys_per_store": 4096,
            "data_log_bytes": 4 * 1024 * 1024,
            "sql_log_bytes": 4 * 1024 * 1024,
            "economy_data_bytes": 16 * 1024 * 1024,
            "economy_sql": True,
            "economy_documents": self._economy_documents,
            "credentials": eco_creds,
        }
        if self._point_reads:
            economy_project.update(economy_inline_values=True, economy_block_cache_bytes=0,
                                   economy_point_reads=True)
        if self._idle_timeout_ms is not None:
            ordinary_project["idle_timeout_ms"] = self._idle_timeout_ms
            economy_project["idle_timeout_ms"] = self._idle_timeout_ms

        self.config_path = self.root / "server.json"
        self.config_path.write_text(json.dumps({
            "bind": "127.0.0.1:0",
            "data_root": str(self.data_root),
            "tls_cert": str(self.cert),
            "tls_key": str(self.key),
            "max_connections": 32,
            "max_concurrent_wakes": 4,
            "max_queued_wakes": 8,
            "timeout_ms": 10000,
            "projects": [ordinary_project, economy_project],
        }))

        self.sqlite = sqlite3.connect(":memory:")
        self.sqlite.execute("PRAGMA foreign_keys = ON")
        self._stack.callback(self.sqlite.close)
        self._stack.callback(self._stop_server)
        self.start_server()
        return self

    def __exit__(self, exc_type, exc, tb):
        self._stack.close()

    def _close_sessions(self):
        for attr in ("ord_session", "eco_session"):
            session = getattr(self, attr)
            if session is not None:
                session.close()
                setattr(self, attr, None)

    def _stop_server(self):
        self._close_sessions()
        if self.process is not None:
            proc = self.process
            self.process = None
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
            if proc.stdout is not None:
                proc.stdout.close()
            return proc.returncode
        return None

    def make_client(self, project, credential="operator", timeout=10):
        return Client(
            host="127.0.0.1",
            port=self.port,
            server_name="localhost",
            project=project,
            credential=credential,
            token=self.tokens[(project, credential)],
            ca_file=self.cert,
            timeout=timeout,
        )

    def start_server(self):
        self.process = subprocess.Popen(
            [self.binary, self.config_path],
            stdout=subprocess.PIPE,
            text=True,
        )
        self.port = ready_port(self.process)
        self.ord_client = self.make_client("ordinary")
        self.eco_client = self.make_client("economy")
        self.ord_session = self.ord_client.open_session()
        self.eco_session = self.eco_client.open_session()

    def restart_server(self):
        returncode = self._stop_server()
        self._testcase.assertEqual(returncode, 0, "emda-server did not drain cleanly")
        self.start_server()

    def _ensure_sessions(self):
        if self.ord_session is None or self.ord_session._stream is None:
            self.ord_session = self.ord_client.open_session()
        if self.eco_session is None or self.eco_session._stream is None:
            self.eco_session = self.eco_client.open_session()

    def exec_ddl(self, statement, *, sqlite_statement=None):
        """Execute DDL in lockstep on ordinary, economy_sql, and sqlite3."""
        self._ensure_sessions()
        ord_res = self.ord_session.sql(statement)
        eco_res = self.eco_session.sql(statement)
        self._testcase.assertEqual(ord_res, eco_res, f"DDL result mismatch for {statement}")
        self.sqlite.execute(sqlite_statement or statement)
        self.sqlite.commit()
        return ord_res

    def exec_write(self, statement, params=(), *, sqlite_statement=None, expect_ok=None):
        """Execute INSERT/UPDATE/DELETE in lockstep and assert exact agreement."""
        self._ensure_sessions()
        emda_params = list(params)
        lite_params = [_sqlite_param(v) for v in params]

        ord_err = eco_err = lite_err = None
        ord_res = eco_res = None
        lite_rowcount = None

        try:
            ord_res = self.ord_session.sql(statement, emda_params)
        except ServerError as err:
            ord_err = err.code

        try:
            eco_res = self.eco_session.sql(statement, emda_params)
        except ServerError as err:
            eco_err = err.code

        try:
            with self.sqlite:
                cur = self.sqlite.execute(sqlite_statement or statement, lite_params)
                lite_rowcount = cur.rowcount
        except sqlite3.Error as err:
            lite_err = str(err)

        ord_ok = ord_err is None
        eco_ok = eco_err is None
        lite_ok = lite_err is None

        if expect_ok is not None:
            self._testcase.assertEqual(
                ord_ok, expect_ok,
                f"ordinary outcome mismatch for {statement} {params!r}: err={ord_err!r}",
            )
            self._testcase.assertEqual(
                eco_ok, expect_ok,
                f"economy outcome mismatch for {statement} {params!r}: err={eco_err!r}",
            )
            self._testcase.assertEqual(
                lite_ok, expect_ok,
                f"sqlite outcome mismatch for {statement} {params!r}: err={lite_err!r}",
            )

        self._testcase.assertEqual(
            ord_ok, eco_ok,
            f"ordinary vs economy accept/reject mismatch for {statement} {params!r}: "
            f"ordinary={ord_err!r} economy={eco_err!r}",
        )
        self._testcase.assertEqual(
            ord_ok, lite_ok,
            f"EMDA vs sqlite accept/reject mismatch for {statement} {params!r}: "
            f"ordinary={ord_err!r} economy={eco_err!r} sqlite={lite_err!r}",
        )

        if ord_ok:
            self._testcase.assertEqual(
                ord_res, eco_res,
                f"ordinary vs economy write result mismatch for {statement} {params!r}",
            )
            if "rows" in ord_res:
                self._testcase.assertEqual(
                    ord_res["rows"], lite_rowcount,
                    f"rowcount mismatch for {statement} {params!r}: "
                    f"emda={ord_res['rows']} sqlite={lite_rowcount}",
                )
            return True, ord_res

        self._testcase.assertEqual(
            ord_err, eco_err,
            f"ordinary vs economy error code mismatch for {statement} {params!r}",
        )
        return False, ord_err

    def assert_query_equal(
        self,
        statement,
        params=(),
        *,
        sqlite_statement=None,
        bool_cols=(),
        read_only=True,
        unordered_against_sqlite=False,
        via_client=False,
    ):
        """Compare SELECT output across ordinary, economy_sql, and sqlite3."""
        emda_params = list(params)
        lite_params = [_sqlite_param(v) for v in params]

        if via_client:
            ord_fn = self.ord_client.sql_read if read_only else self.ord_client.sql
            eco_fn = self.eco_client.sql_read if read_only else self.eco_client.sql
        else:
            self._ensure_sessions()
            ord_fn = self.ord_session.sql_read if read_only else self.ord_session.sql
            eco_fn = self.eco_session.sql_read if read_only else self.eco_session.sql

        try:
            ord_res = ord_fn(statement, emda_params)
        except ServerError as err:
            self._testcase.fail(
                f"ordinary query failed with {err.code!r}: {statement} params={params!r}"
            )
        try:
            eco_res = eco_fn(statement, emda_params)
        except ServerError as err:
            self._testcase.fail(
                f"economy query failed with {err.code!r}: {statement} params={params!r}"
            )

        # ordinary and economy_sql must agree identically (columns + row order + types).
        self._testcase.assertEqual(
            ord_res["columns"],
            eco_res["columns"],
            f"ordinary vs economy column mismatch for {statement}",
        )
        _assert_rows_equal(
            self._testcase,
            ord_res["rows"],
            eco_res["rows"],
            f"ordinary vs economy [{statement}] params={params!r}",
        )

        cur = self.sqlite.execute(sqlite_statement or statement, lite_params)
        lite_cols = [desc[0].lower() for desc in cur.description]
        bool_set = set(bool_cols)
        lite_rows = [
            [_normalize_sqlite_cell(cell, idx in bool_set) for idx, cell in enumerate(row)]
            for row in cur.fetchall()
        ]

        self._testcase.assertEqual(
            [c.lower() for c in ord_res["columns"]],
            lite_cols,
            f"EMDA vs sqlite column names mismatch for {statement}",
        )

        if unordered_against_sqlite:
            _assert_rows_equal(
                self._testcase,
                sorted(ord_res["rows"], key=_sort_key),
                sorted(lite_rows, key=_sort_key),
                f"EMDA vs sqlite (unordered) [{statement}] params={params!r}",
            )
        else:
            _assert_rows_equal(
                self._testcase,
                ord_res["rows"],
                lite_rows,
                f"EMDA vs sqlite [{statement}] params={params!r}",
            )
        return ord_res


class SqlOracleTest(unittest.TestCase):
    def test_deterministic_crud_updates_sort_grouping_and_alter_match_sqlite(self):
        """Compare seeded CRUD, PK moves, sorting, grouping, subqueries, and ALTER TABLE."""
        with _OracleCluster(self) as cluster:
            cluster.exec_ddl(
                "CREATE TABLE items ("
                "id INTEGER PRIMARY KEY, "
                "code VARCHAR(32) UNIQUE, "
                "grp TEXT, "
                "n INTEGER, "
                "r REAL, "
                "flag BOOLEAN NOT NULL DEFAULT FALSE, "
                "note TEXT DEFAULT 'none', "
                "UNIQUE (grp, n)"
                ")"
            )
            cluster.exec_ddl(
                "CREATE TABLE composite_items ("
                "tenant VARCHAR(16), "
                "seq INTEGER, "
                "score REAL, "
                "label TEXT DEFAULT 'init', "
                "active BOOLEAN, "
                "PRIMARY KEY (tenant, seq)"
                ")"
            )

            rng = random.Random(0xE3DA_0001)
            groups = ["alpha", "beta", "gamma", "İpek", "é", None]
            notes = ["", "a", "A", "ab", "çığ", "z", None]

            def maybe_null(value, p=0.2):
                return None if rng.random() < p else value

            # Seed items with intentional UNIQUE collisions and multiple NULLs.
            inserted_ids = []
            for step in range(44):
                row_id = (step * 11 % 47) - 20
                if step % 5 == 0:
                    code = None
                elif step % 9 == 0 and step > 0:
                    code = "dup-code"
                else:
                    code = f"code-{step:02d}"
                grp = rng.choice(groups)
                n = maybe_null(rng.randint(-4, 4), p=0.25)
                r = maybe_null((rng.randint(-6, 6)) / 4.0, p=0.2)
                flag = rng.choice([True, False])
                note = rng.choice(notes)
                if step % 6 == 0:
                    # Exercise column defaults by omitting flag and note.
                    ok, _ = cluster.exec_write(
                        "INSERT INTO items (id, code, grp, n, r) VALUES (?, ?, ?, ?, ?)",
                        (row_id, code, grp, n, r),
                    )
                else:
                    ok, _ = cluster.exec_write(
                        "INSERT INTO items (id, code, grp, n, r, flag, note) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (row_id, code, grp, n, r, flag, note),
                    )
                if ok:
                    inserted_ids.append(row_id)

            self.assertGreaterEqual(len(inserted_ids), 24)
            # Duplicate NULLs in single and composite UNIQUE columns must both succeed.
            cluster.exec_write(
                "INSERT INTO items (id, code, grp, n, r, flag, note) "
                "VALUES (500, NULL, 'alpha', NULL, 0.0, TRUE, 'null-u1'), "
                "(501, NULL, 'alpha', NULL, -0.0, FALSE, 'null-u2')",
                expect_ok=True,
            )

            # Seed composite PK table with a multi-row batch.
            comp_rows = [
                ("t1", 1, 1.5, "one", True),
                ("t1", 2, None, "two", False),
                ("t1", 3, -2.25, None, True),
                ("t2", 1, 1.5, "two", None),
                ("t2", 2, 4.0, "four", True),
                ("t3", 1, 0.0, "zero", False),
                ("t3", 5, 10.5, "five", True),
                ("İpek", 1, 2.5, "utf8", True),
            ]
            placeholders = ", ".join(["(?, ?, ?, ?, ?)"] * len(comp_rows))
            flat_params = [cell for row in comp_rows for cell in row]
            cluster.exec_write(
                f"INSERT INTO composite_items (tenant, seq, score, label, active) VALUES {placeholders}",
                flat_params,
                expect_ok=True,
            )
            # Exercise DEFAULT on composite PK table.
            cluster.exec_write(
                "INSERT INTO composite_items (tenant, seq, score, active) VALUES ('t2', 9, 9.5, FALSE)",
                expect_ok=True,
            )

            # Updates: point, filtered, scalar PK move, composite PK move, subquery SET, and rollback.
            first_id = min(inserted_ids)
            last_id = max(inserted_ids)
            cluster.exec_write(
                "UPDATE items SET note = ?, flag = ? WHERE id = ?",
                ("updated-point", True, first_id),
                expect_ok=True,
            )
            cluster.exec_write(
                "UPDATE items SET r = ? WHERE grp IS NULL AND flag = FALSE",
                (3.25,),
                expect_ok=True,
            )
            # Scalar primary-key move.
            cluster.exec_write(
                "UPDATE items SET id = ?, note = ? WHERE id = ?",
                (900, "moved-pk", last_id),
                expect_ok=True,
            )
            # Scalar PK move collision must fail and roll back cleanly.
            cluster.exec_write(
                "UPDATE items SET id = ?, note = 'must-rollback' WHERE id = ?",
                (first_id, 900),
                expect_ok=False,
            )
            # Composite primary-key move (both components changed).
            cluster.exec_write(
                "UPDATE composite_items SET tenant = ?, seq = ?, label = ? "
                "WHERE tenant = ? AND seq = ?",
                ("t1", 99, "moved-composite", "t3", 5),
                expect_ok=True,
            )
            # Composite PK move collision must fail and roll back.
            cluster.exec_write(
                "UPDATE composite_items SET tenant = 't1', seq = 1, label = 'bad' "
                "WHERE tenant = 't1' AND seq = 99",
                expect_ok=False,
            )
            # Update SET via scalar subquery.
            cluster.exec_write(
                "UPDATE composite_items SET score = (SELECT MAX(r) FROM items WHERE r IS NOT NULL) "
                "WHERE tenant = 't1' AND seq = 2",
                expect_ok=True,
            )
            # Deletes: point + subquery IN.
            cluster.exec_write("DELETE FROM items WHERE id = ?", (501,), expect_ok=True)
            cluster.exec_write(
                "DELETE FROM composite_items WHERE seq IN (SELECT seq FROM composite_items WHERE score = 0.0)",
                expect_ok=True,
            )

            # Full table snapshots (also check via_client=True once per table).
            cluster.assert_query_equal(
                "SELECT id, code, grp, n, r, flag, note FROM items",
                sqlite_statement="SELECT id, code, grp, n, r, flag, note FROM items ORDER BY id ASC",
                bool_cols=(5,),
                via_client=True,
            )
            cluster.assert_query_equal(
                "SELECT tenant, seq, score, label, active FROM composite_items",
                sqlite_statement=(
                    "SELECT tenant, seq, score, label, active FROM composite_items "
                    "ORDER BY tenant ASC, seq ASC"
                ),
                bool_cols=(4,),
                via_client=True,
            )

            # Deterministic sort / filter / 3VL / pagination oracle matrix (80 queries).
            columns = ["id", "code", "grp", "n", "r", "flag", "note"]
            predicates = [
                ("", ()),
                ("WHERE n > ?", (0,)),
                ("WHERE r <= ? OR grp = ?", (0.5, "alpha")),
                ("WHERE NOT (flag = TRUE) OR n IS NULL", ()),
                ("WHERE id >= ? AND id < ?", (-10, 25)),
                ("WHERE note IS NOT NULL AND flag = TRUE", ()),
                ("WHERE code IS NULL", ()),
                ("WHERE grp = ? AND r IS NOT NULL", ("beta",)),
                ("WHERE n = 1.0 OR n = -2.0", ()),
                ("WHERE id IN (SELECT seq FROM composite_items WHERE active = TRUE)", ()),
                ("WHERE grp NOT IN (SELECT tenant FROM composite_items WHERE score > 5.0)", ()),
                (
                    "WHERE EXISTS (SELECT 1 FROM composite_items "
                    "WHERE composite_items.seq = items.id AND composite_items.active = TRUE)",
                    (),
                ),
            ]
            for q_idx in range(80):
                n_keys = 1 + rng.randrange(3)
                order_parts = []
                for _ in range(n_keys):
                    col = rng.choice(columns)
                    direction = rng.choice(["", " ASC", " DESC"])
                    nulls = rng.choice(["", " NULLS FIRST", " NULLS LAST"])
                    order_parts.append(f"{col}{direction}{nulls}")
                predicate, params = predicates[q_idx % len(predicates)]
                limit_mode = rng.randrange(4)
                if limit_mode == 0:
                    limit_sql = ""
                elif limit_mode == 1:
                    limit_sql = f" LIMIT {rng.randrange(15)}"
                else:
                    limit_sql = f" LIMIT {rng.randrange(20)} OFFSET {rng.randrange(45)}"
                order_sql = ", ".join(order_parts)
                emda_sql = f"SELECT id, code, grp, n, r, flag, note FROM items {predicate} ORDER BY {order_sql}{limit_sql}"
                lite_sql = (
                    f"SELECT id, code, grp, n, r, flag, note FROM items {predicate} "
                    f"ORDER BY {order_sql}, id ASC{limit_sql}"
                )
                cluster.assert_query_equal(
                    emda_sql,
                    params,
                    sqlite_statement=lite_sql,
                    bool_cols=(5,),
                    read_only=(q_idx % 5 != 0),
                )

            # Grouping, aggregates, HAVING, and empty-set aggregate edge cases.
            agg_queries = [
                (
                    "SELECT COUNT(*) AS cnt, COUNT(n) AS cn, COUNT(DISTINCT n) AS cdn, "
                    "SUM(n) AS sn, AVG(n) AS an, MIN(n) AS min_n, MAX(n) AS max_n, "
                    "MIN(r) AS min_r, MAX(r) AS max_r, MIN(note) AS min_s, MAX(note) AS max_s, "
                    "MIN(flag) AS min_b, MAX(flag) AS max_b FROM items",
                    None,
                    (11, 12),
                ),
                # Empty input: ungrouped aggregates return one row with 0 / NULL.
                (
                    "SELECT COUNT(*) AS cnt, COUNT(n) AS cn, COUNT(DISTINCT n) AS cdn, "
                    "SUM(n) AS sn, AVG(n) AS an, MIN(n) AS min_n, MAX(flag) AS max_b "
                    "FROM items WHERE id = -99999",
                    None,
                    (6,),
                ),
                # Empty input: grouped aggregates return zero rows.
                (
                    "SELECT grp, COUNT(*) AS cnt FROM items WHERE id = -99999 GROUP BY grp",
                    None,
                    (),
                ),
                # Unordered GROUP BY: EMDA guarantees ascending NULLS FIRST group order.
                (
                    "SELECT grp, COUNT(*) AS cnt, COUNT(n) AS cn, COUNT(DISTINCT n) AS cdn, "
                    "SUM(n) AS sn, AVG(n) AS an, SUM(r) AS sr, AVG(r) AS ar, "
                    "MIN(note) AS min_note, MAX(flag) AS max_flag "
                    "FROM items GROUP BY grp",
                    "SELECT grp, COUNT(*) AS cnt, COUNT(n) AS cn, COUNT(DISTINCT n) AS cdn, "
                    "SUM(n) AS sn, AVG(n) AS an, SUM(r) AS sr, AVG(r) AS ar, "
                    "MIN(note) AS min_note, MAX(flag) AS max_flag "
                    "FROM items GROUP BY grp ORDER BY grp ASC NULLS FIRST",
                    (9,),
                ),
                # Multi-column GROUP BY with HAVING and alias ORDER BY + LIMIT/OFFSET.
                (
                    "SELECT grp, flag, COUNT(*) AS cnt, SUM(n) AS total_n, MAX(r) AS top_r "
                    "FROM items GROUP BY grp, flag "
                    "HAVING COUNT(*) >= 1 AND (SUM(n) IS NOT NULL OR MAX(r) IS NOT NULL) "
                    "ORDER BY cnt DESC, total_n ASC NULLS LAST, grp ASC NULLS FIRST, flag ASC "
                    "LIMIT 10 OFFSET 1",
                    None,
                    (1,),
                ),
                # Aggregate call in ORDER BY + unaliased column names.
                (
                    "SELECT grp, COUNT(*), SUM(n), MIN(r) FROM items "
                    "GROUP BY grp HAVING COUNT(*) >= 2 "
                    "ORDER BY COUNT(*) DESC, SUM(n) DESC NULLS LAST, grp ASC NULLS FIRST",
                    None,
                    (),
                ),
                # Composite PK table grouping.
                (
                    "SELECT tenant, COUNT(*) AS cnt, AVG(score) AS avg_score, MIN(active) AS min_act "
                    "FROM composite_items GROUP BY tenant ORDER BY tenant ASC",
                    None,
                    (3,),
                ),
            ]
            for emda_sql, lite_sql, bool_cols in agg_queries:
                cluster.assert_query_equal(
                    emda_sql,
                    sqlite_statement=lite_sql,
                    bool_cols=bool_cols,
                )

            # ALTER TABLE ADD / RENAME COLUMN / DROP COLUMN / RENAME TO parity.
            cluster.exec_ddl("CREATE TABLE mig (id INTEGER PRIMARY KEY, a TEXT NOT NULL, b INTEGER)")
            cluster.exec_write(
                "INSERT INTO mig (id, a, b) VALUES (1, 'one', 10), (2, 'two', NULL)",
                expect_ok=True,
            )
            cluster.exec_ddl("ALTER TABLE mig ADD COLUMN extra TEXT")
            cluster.exec_write("UPDATE mig SET extra = 'added' WHERE id = 1", expect_ok=True)
            cluster.exec_ddl("ALTER TABLE mig RENAME COLUMN b TO score")
            cluster.exec_ddl("ALTER TABLE mig DROP COLUMN extra")
            cluster.exec_ddl("ALTER TABLE mig RENAME TO mig_v2")
            cluster.assert_query_equal(
                "SELECT id, a, score FROM mig_v2 ORDER BY id ASC",
            )

    def test_joins_ctes_and_recursive_queries_match_sqlite(self):
        """Compare INNER/LEFT/RIGHT/FULL joins, grouped joins, derived tables, and CTEs."""
        with _OracleCluster(self) as cluster:
            cluster.exec_ddl(
                "CREATE TABLE depts ("
                "id INTEGER PRIMARY KEY, "
                "code VARCHAR(16) UNIQUE NOT NULL, "
                "name TEXT NOT NULL, "
                "parent_id INTEGER"
                ")"
            )
            cluster.exec_ddl(
                "CREATE TABLE emps ("
                "id INTEGER PRIMARY KEY, "
                "name TEXT NOT NULL, "
                "dept_id INTEGER, "
                "rank_real REAL, "
                "active BOOLEAN NOT NULL"
                ")"
            )
            cluster.exec_ddl(
                "CREATE TABLE tasks ("
                "id INTEGER PRIMARY KEY, "
                "emp_id INTEGER, "
                "points INTEGER, "
                "tag TEXT, "
                "rank_int INTEGER"
                ")"
            )

            cluster.exec_write(
                "INSERT INTO depts (id, code, name, parent_id) VALUES "
                "(1, 'ENG', 'Engineering', NULL), "
                "(2, 'CORE', 'Core Storage', 1), "
                "(3, 'SQL', 'Query Engine', 2), "
                "(4, 'OPS', 'Operations', 1), "
                "(5, 'EMPTY', 'Empty Dept', NULL)",
                expect_ok=True,
            )
            cluster.exec_write(
                "INSERT INTO emps (id, name, dept_id, rank_real, active) VALUES "
                "(10, 'Ada', 2, 1.0, TRUE), "
                "(11, 'Bora', 2, 2.0, TRUE), "
                "(12, 'Cem', 3, 2.5, FALSE), "
                "(13, 'Deniz', 4, 3.0, TRUE), "
                "(14, 'Ece', NULL, 2.0, TRUE), "
                "(15, 'Firat', 99, 1.0, FALSE)",
                expect_ok=True,
            )
            cluster.exec_write(
                "INSERT INTO tasks (id, emp_id, points, tag, rank_int) VALUES "
                "(100, 10, 5, 'io', 1), "
                "(101, 10, 8, 'sql', 2), "
                "(102, 11, 3, 'io', 2), "
                "(103, 12, NULL, 'sql', 3), "
                "(104, 14, 7, 'ops', 2), "
                "(105, NULL, 4, 'orphan', 1), "
                "(106, 777, 9, 'missing-emp', 1)",
                expect_ok=True,
            )

            def run_join_suite():
                queries = [
                    # INNER JOIN
                    (
                        "SELECT e.id, e.name, d.code, d.name "
                        "FROM emps e INNER JOIN depts d ON e.dept_id = d.id "
                        "ORDER BY e.id ASC",
                        (),
                        (),
                    ),
                    # LEFT JOIN: ON filter vs WHERE filter distinction.
                    (
                        "SELECT e.id, e.name, d.code "
                        "FROM emps e LEFT JOIN depts d ON e.dept_id = d.id AND d.id <> 4 "
                        "ORDER BY e.id ASC",
                        (),
                        (),
                    ),
                    (
                        "SELECT e.id, e.name, d.code "
                        "FROM emps e LEFT JOIN depts d ON e.dept_id = d.id "
                        "WHERE d.id IS NULL OR e.active = TRUE "
                        "ORDER BY e.id ASC",
                        (),
                        (),
                    ),
                    # RIGHT OUTER JOIN preserving unmatched departments (EMPTY, ENG).
                    (
                        "SELECT d.id, d.code, e.id, e.name "
                        "FROM emps e RIGHT OUTER JOIN depts d ON e.dept_id = d.id "
                        "ORDER BY d.id ASC, e.id ASC NULLS FIRST",
                        (),
                        (),
                    ),
                    # FULL OUTER JOIN preserving unmatched rows on both sides.
                    (
                        "SELECT e.id, e.name, d.id, d.code "
                        "FROM emps e FULL OUTER JOIN depts d ON e.dept_id = d.id "
                        "ORDER BY e.id ASC NULLS LAST, d.id ASC NULLS LAST",
                        (),
                        (),
                    ),
                    # 3-way chain with mixed LEFT and INNER joins.
                    (
                        "SELECT e.id, d.code, t.id, t.points "
                        "FROM emps e "
                        "LEFT JOIN depts d ON e.dept_id = d.id "
                        "LEFT JOIN tasks t ON t.emp_id = e.id "
                        "ORDER BY e.id ASC, t.id ASC NULLS FIRST",
                        (),
                        (),
                    ),
                    # 3-way chain with FULL JOIN followed by LEFT JOIN and WHERE.
                    (
                        "SELECT e.id, d.code, t.id "
                        "FROM emps e "
                        "FULL JOIN depts d ON e.dept_id = d.id "
                        "LEFT JOIN tasks t ON t.emp_id = e.id "
                        "WHERE t.points IS NULL OR t.points >= ? "
                        "ORDER BY e.id ASC NULLS LAST, d.code ASC NULLS LAST, t.id ASC NULLS LAST",
                        (5,),
                        (),
                    ),
                    # Exact numeric join key comparison: REAL rank_real = INTEGER rank_int (2.5 never matches).
                    (
                        "SELECT e.id, e.rank_real, t.id, t.rank_int "
                        "FROM emps e INNER JOIN tasks t ON e.rank_real = t.rank_int "
                        "ORDER BY e.id ASC, t.id ASC",
                        (),
                        (),
                    ),
                    # Grouped aggregate over LEFT JOIN with HAVING, ORDER BY, LIMIT/OFFSET.
                    (
                        "SELECT d.id, d.code, COUNT(e.id) AS emp_cnt, COUNT(t.id) AS task_cnt, "
                        "COUNT(DISTINCT t.tag) AS tag_cnt, SUM(t.points) AS total_pts, "
                        "AVG(t.points) AS avg_pts "
                        "FROM depts d "
                        "LEFT JOIN emps e ON e.dept_id = d.id "
                        "LEFT JOIN tasks t ON t.emp_id = e.id "
                        "GROUP BY d.id, d.code "
                        "HAVING COUNT(t.id) >= 0 "
                        "ORDER BY total_pts DESC NULLS LAST, d.id ASC "
                        "LIMIT 4 OFFSET 0",
                        (),
                        (),
                    ),
                    # Ungrouped aggregate over FULL JOIN.
                    (
                        "SELECT COUNT(*) AS rows_cnt, COUNT(e.id) AS matched_emps, "
                        "COUNT(d.id) AS matched_depts, MIN(e.active) AS min_active "
                        "FROM emps e FULL JOIN depts d ON e.dept_id = d.id",
                        (),
                        (3,),
                    ),
                    # Derived table joined with base table.
                    (
                        "SELECT d.code, s.emp_id, s.total_pts "
                        "FROM depts d "
                        "LEFT JOIN ("
                        "SELECT emp_id, SUM(points) AS total_pts FROM tasks "
                        "WHERE emp_id IS NOT NULL GROUP BY emp_id"
                        ") AS s ON s.emp_id = d.id "
                        "ORDER BY d.id ASC",
                        (),
                        (),
                    ),
                    # Non-recursive WITH CTE referenced twice in a join.
                    (
                        "WITH active_emps AS ("
                        "SELECT id, name, dept_id FROM emps WHERE active = TRUE"
                        ") "
                        "SELECT a.id, a.name, d.code "
                        "FROM active_emps a LEFT JOIN depts d ON a.dept_id = d.id "
                        "ORDER BY a.id ASC",
                        (),
                        (),
                    ),
                    # WITH RECURSIVE hierarchy traversal (Engineering -> Core -> Query, Operations).
                    (
                        "WITH RECURSIVE tree (id, name, parent_id) AS ("
                        "SELECT id, name, parent_id FROM depts WHERE id = 1 "
                        "UNION ALL "
                        "SELECT d.id, d.name, d.parent_id FROM depts d "
                        "JOIN tree t ON d.parent_id = t.id"
                        ") "
                        "SELECT id, name, parent_id FROM tree ORDER BY id ASC",
                        (),
                        (),
                    ),
                ]
                for sql, params, bool_cols in queries:
                    cluster.assert_query_equal(sql, params, bool_cols=bool_cols)

                # Unordered join: ordinary == economy exact order; multiset matches sqlite3.
                cluster.assert_query_equal(
                    "SELECT e.id, d.code FROM emps e LEFT JOIN depts d ON e.dept_id = d.id",
                    unordered_against_sqlite=True,
                )

            run_join_suite()

            # Mutate joined tables and re-verify the entire join suite.
            cluster.exec_write("UPDATE emps SET dept_id = 5, active = TRUE WHERE id = 15", expect_ok=True)
            cluster.exec_write("UPDATE tasks SET points = 12 WHERE id = 103", expect_ok=True)
            cluster.exec_write("DELETE FROM tasks WHERE id = 105", expect_ok=True)
            run_join_suite()

    def test_constraints_and_referential_actions_match_sqlite(self):
        """Compare PK, UNIQUE, NOT NULL, CHECK, FK actions, atomicity, and server boundaries."""
        with _OracleCluster(self) as cluster:
            # Parent + child tables exercising CHECK, UNIQUE, composite PK/FK, CASCADE, SET NULL, RESTRICT.
            cluster.exec_ddl(
                "CREATE TABLE orgs ("
                "id INTEGER PRIMARY KEY, "
                "slug VARCHAR(16) UNIQUE NOT NULL, "
                "lo INTEGER NOT NULL DEFAULT 0, "
                "hi INTEGER NOT NULL DEFAULT 10, "
                "CHECK (lo <= hi)"
                ")"
            )
            cluster.exec_ddl(
                "CREATE TABLE members ("
                "id INTEGER PRIMARY KEY, "
                "org_id INTEGER REFERENCES orgs(id) ON DELETE CASCADE ON UPDATE CASCADE, "
                "manager_id INTEGER REFERENCES members(id) ON DELETE SET NULL, "
                "email VARCHAR(32) UNIQUE, "
                "score INTEGER CHECK (score >= 0 AND score <= 100)"
                ")"
            )
            cluster.exec_ddl(
                "CREATE TABLE audits ("
                "id INTEGER PRIMARY KEY, "
                "member_id INTEGER REFERENCES members(id) ON DELETE RESTRICT, "
                "note TEXT NOT NULL"
                ")"
            )
            cluster.exec_ddl(
                "CREATE TABLE buckets ("
                "org_id INTEGER NOT NULL, "
                "slot INTEGER NOT NULL, "
                "cap INTEGER NOT NULL CHECK (cap > 0), "
                "PRIMARY KEY (org_id, slot)"
                ")"
            )
            cluster.exec_ddl(
                "CREATE TABLE bucket_entries ("
                "id INTEGER PRIMARY KEY, "
                "org_id INTEGER, "
                "slot INTEGER, "
                "label TEXT NOT NULL, "
                "FOREIGN KEY (org_id, slot) REFERENCES buckets (org_id, slot) "
                "ON DELETE CASCADE ON UPDATE CASCADE"
                ")"
            )
            cluster.exec_ddl(
                "CREATE TABLE nullable_refs ("
                "id INTEGER PRIMARY KEY, "
                "org_id INTEGER REFERENCES orgs(id) ON DELETE SET NULL ON UPDATE SET NULL, "
                "tag TEXT NOT NULL"
                ")"
            )

            # Valid seed rows.
            cluster.exec_write(
                "INSERT INTO orgs (id, slug, lo, hi) VALUES (1, 'acme', 1, 5), (2, 'beta', 0, 10), (3, 'gamma', 2, 2)",
                expect_ok=True,
            )
            # Default columns satisfy CHECK (0 <= 10).
            cluster.exec_write("INSERT INTO orgs (id, slug) VALUES (4, 'defaults')", expect_ok=True)

            # CHECK violation (lo > hi) rejected on INSERT and UPDATE.
            cluster.exec_write("INSERT INTO orgs (id, slug, lo, hi) VALUES (5, 'bad', 9, 3)", expect_ok=False)
            cluster.exec_write("UPDATE orgs SET lo = 99 WHERE id = 1", expect_ok=False)

            # Duplicate PK, duplicate UNIQUE, NOT NULL violation.
            cluster.exec_write("INSERT INTO orgs (id, slug, lo, hi) VALUES (1, 'dup-pk', 0, 1)", expect_ok=False)
            cluster.exec_write("INSERT INTO orgs (id, slug, lo, hi) VALUES (6, 'acme', 0, 1)", expect_ok=False)
            cluster.exec_write("INSERT INTO orgs (id, slug, lo, hi) VALUES (7, NULL, 0, 1)", expect_ok=False)
            # Scalar NULL primary key: EMDA rejects NULL PKs (unlike SQLite INTEGER PRIMARY KEY auto-rowid).
            for session in (cluster.ord_session, cluster.eco_session):
                with self.assertRaisesRegex(ServerError, "^invalid_operation$"):
                    session.sql("INSERT INTO orgs (id, slug, lo, hi) VALUES (NULL, 'null-pk', 0, 1)")

            # Multi-row INSERT atomicity: row 1 valid, row 2 violates CHECK -> row 1 must not commit.
            cluster.exec_write(
                "INSERT INTO orgs (id, slug, lo, hi) VALUES (8, 'atomic-ok', 1, 2), (9, 'atomic-bad', 5, 1)",
                expect_ok=False,
            )

            # Members: NULL score passes CHECK, NULL email allowed multiple times, self-FK works.
            cluster.exec_write(
                "INSERT INTO members (id, org_id, manager_id, email, score) VALUES "
                "(10, 1, NULL, 'lead@acme', 90), "
                "(11, 1, 10, NULL, NULL), "
                "(12, 1, 10, NULL, 50), "
                "(13, 2, NULL, 'solo@beta', 100), "
                "(14, NULL, NULL, 'unassigned@x', 0)",
                expect_ok=True,
            )
            # CHECK failures on members (score < 0 or > 100), FK violation (missing org_id / manager_id).
            cluster.exec_write(
                "INSERT INTO members (id, org_id, manager_id, email, score) VALUES (15, 1, NULL, 'neg@x', -1)",
                expect_ok=False,
            )
            cluster.exec_write(
                "INSERT INTO members (id, org_id, manager_id, email, score) VALUES (16, 1, NULL, 'hi@x', 101)",
                expect_ok=False,
            )
            cluster.exec_write(
                "INSERT INTO members (id, org_id, manager_id, email, score) VALUES (17, 999, NULL, 'no-org@x', 10)",
                expect_ok=False,
            )
            cluster.exec_write(
                "INSERT INTO members (id, org_id, manager_id, email, score) VALUES (18, 1, 999, 'no-mgr@x', 10)",
                expect_ok=False,
            )

            # Audit row with ON DELETE RESTRICT referencing member 13.
            cluster.exec_write("INSERT INTO audits (id, member_id, note) VALUES (1, 13, 'protected')", expect_ok=True)
            # Deleting member 13 or org 2 (which would cascade to member 13) must fail due to RESTRICT!
            cluster.exec_write("DELETE FROM members WHERE id = 13", expect_ok=False)
            cluster.exec_write("DELETE FROM orgs WHERE id = 2", expect_ok=False)

            # Self-referencing ON DELETE SET NULL: deleting manager 10 clears manager_id on 11 and 12.
            cluster.exec_write("DELETE FROM members WHERE id = 10", expect_ok=True)

            # ON UPDATE CASCADE & ON UPDATE SET NULL on orgs.id:
            cluster.exec_write("INSERT INTO nullable_refs (id, org_id, tag) VALUES (1, 1, 'watch'), (2, 3, 'keep')", expect_ok=True)
            cluster.exec_write("UPDATE orgs SET id = 101 WHERE id = 1", expect_ok=True)

            # Composite PK / FK with NULL component exemption + ON UPDATE CASCADE + ON DELETE CASCADE.
            cluster.exec_write(
                "INSERT INTO buckets (org_id, slot, cap) VALUES (101, 1, 5), (101, 2, 10)",
                expect_ok=True,
            )
            # Duplicate composite PK & NULL PK component rejected.
            cluster.exec_write("INSERT INTO buckets (org_id, slot, cap) VALUES (101, 1, 9)", expect_ok=False)
            cluster.exec_write("INSERT INTO buckets (org_id, slot, cap) VALUES (101, NULL, 9)", expect_ok=False)

            cluster.exec_write(
                "INSERT INTO bucket_entries (id, org_id, slot, label) VALUES "
                "(1, 101, 1, 'bound-1'), "
                "(2, 101, 2, 'bound-2'), "
                "(3, 101, NULL, 'partial-null-exempt'), "
                "(4, NULL, 99, 'partial-null-exempt-2')",
                expect_ok=True,
            )
            # Non-null missing composite tuple rejected.
            cluster.exec_write(
                "INSERT INTO bucket_entries (id, org_id, slot, label) VALUES (5, 101, 99, 'missing-parent')",
                expect_ok=False,
            )
            # Composite ON UPDATE CASCADE.
            cluster.exec_write("UPDATE buckets SET slot = 11 WHERE org_id = 101 AND slot = 1", expect_ok=True)
            # Composite ON DELETE CASCADE.
            cluster.exec_write("DELETE FROM buckets WHERE org_id = 101 AND slot = 2", expect_ok=True)

            # ON DELETE CASCADE (orgs -> members) and ON DELETE SET NULL (orgs -> nullable_refs).
            cluster.exec_write("DELETE FROM orgs WHERE id = 101", expect_ok=True)
            cluster.exec_write("DELETE FROM orgs WHERE id = 3", expect_ok=True)

            # Remove RESTRICT blocker and verify org 2 now cascades cleanly.
            cluster.exec_write("DELETE FROM audits WHERE id = 1", expect_ok=True)
            cluster.exec_write("DELETE FROM orgs WHERE id = 2", expect_ok=True)

            # ON DELETE SET NULL blocked atomically when child CHECK forbids NULL parent.
            cluster.exec_ddl(
                "CREATE TABLE checked_refs ("
                "id INTEGER PRIMARY KEY, "
                "org_id INTEGER REFERENCES orgs(id) ON DELETE SET NULL, "
                "pinned BOOLEAN NOT NULL, "
                "CHECK (NOT pinned OR org_id IS NOT NULL)"
                ")"
            )
            cluster.exec_write(
                "INSERT INTO checked_refs (id, org_id, pinned) VALUES (1, 4, TRUE)",
                expect_ok=True,
            )
            # Deleting org 4 would SET NULL org_id while pinned = TRUE -> CHECK violation -> whole delete rolls back!
            cluster.exec_write("DELETE FROM orgs WHERE id = 4", expect_ok=False)
            cluster.exec_write("UPDATE checked_refs SET pinned = FALSE WHERE id = 1", expect_ok=True)
            cluster.exec_write("DELETE FROM orgs WHERE id = 4", expect_ok=True)

            # UNIQUE slot cleanup and reuse after UPDATE to NULL and after DELETE.
            cluster.exec_write("INSERT INTO orgs (id, slug, lo, hi) VALUES (20, 'reusable', 0, 1)", expect_ok=True)
            cluster.exec_write("INSERT INTO members (id, org_id, manager_id, email, score) VALUES (50, 20, NULL, 'reuse@x', 10)", expect_ok=True)
            cluster.exec_write("INSERT INTO members (id, org_id, manager_id, email, score) VALUES (51, 20, NULL, 'reuse@x', 20)", expect_ok=False)
            cluster.exec_write("UPDATE members SET email = NULL WHERE id = 50", expect_ok=True)
            cluster.exec_write("INSERT INTO members (id, org_id, manager_id, email, score) VALUES (51, 20, NULL, 'reuse@x', 20)", expect_ok=True)
            cluster.exec_write("DELETE FROM members WHERE id = 51", expect_ok=True)
            cluster.exec_write("INSERT INTO members (id, org_id, manager_id, email, score) VALUES (52, 20, NULL, 'reuse@x', 30)", expect_ok=True)

            # Compare every table exactly against sqlite3.
            for sql in (
                "SELECT id, slug, lo, hi FROM orgs ORDER BY id ASC",
                "SELECT id, org_id, manager_id, email, score FROM members ORDER BY id ASC",
                "SELECT id, member_id, note FROM audits ORDER BY id ASC",
                "SELECT org_id, slot, cap FROM buckets ORDER BY org_id ASC, slot ASC",
                "SELECT id, org_id, slot, label FROM bucket_entries ORDER BY id ASC",
                "SELECT id, org_id, tag FROM nullable_refs ORDER BY id ASC",
                "SELECT id, org_id, pinned FROM checked_refs ORDER BY id ASC",
            ):
                cluster.assert_query_equal(sql, bool_cols=(2,) if "checked_refs" in sql else ())

            # Verify documented EMDA-DB strictness & TLS server boundaries (not enforced by sqlite3):
            # 1. VARCHAR(16) overflow rejected by both ordinary and economy_sql.
            for session in (cluster.ord_session, cluster.eco_session):
                with self.assertRaisesRegex(ServerError, "^invalid_operation$"):
                    session.sql("INSERT INTO orgs (id, slug, lo, hi) VALUES (50, ?, 0, 1)", ["x" * 17])
                # 2. Strict type mismatch (TEXT into INTEGER) rejected.
                with self.assertRaisesRegex(ServerError, "^invalid_operation$"):
                    session.sql("INSERT INTO orgs (id, slug, lo, hi) VALUES (51, 'type-err', 'bad', 1)")
                # 3. Online multi-transaction DDL (CREATE INDEX / DROP TABLE) is rejected inside
                #    the server's single-transaction SQL executor for both ordinary and economy_sql.
                with self.assertRaisesRegex(ServerError, "^invalid_operation$"):
                    session.sql("CREATE INDEX idx_orgs_lo ON orgs (lo)")
                with self.assertRaisesRegex(ServerError, "^invalid_operation$"):
                    session.sql("DROP TABLE audits")
                # 4. sql_read refuses mutations and DDL.
                for write_stmt in (
                    "INSERT INTO orgs (id, slug, lo, hi) VALUES (60, 'ro', 0, 1)",
                    "UPDATE orgs SET lo = 0 WHERE id = 20",
                    "DELETE FROM orgs WHERE id = 20",
                    "CREATE TABLE ro_blocked (id INTEGER PRIMARY KEY)",
                ):
                    with self.assertRaisesRegex(ServerError, "^invalid_operation$"):
                        session.sql_read(write_stmt)
            # 5. economy_sql enforces tighter max_text_bytes (512 vs ordinary 4096).
            cluster.exec_ddl("CREATE TABLE text_limits (id INTEGER PRIMARY KEY, body TEXT)")
            cluster.ord_session.sql("INSERT INTO text_limits VALUES (1, ?)", ["a" * 513])
            with self.assertRaisesRegex(ServerError, "^limit$"):
                cluster.eco_session.sql("INSERT INTO text_limits VALUES (1, ?)", ["a" * 513])
            self.assertEqual(
                cluster.eco_session.sql_read("SELECT id FROM text_limits")["rows"],
                [],
            )

    def test_same_name_isolation_reclaim_idle_wake_and_restart_exact_oracle(self):
        """Verify same-name SQL/Document/KV isolation and exact oracle parity across reclaim, idle wake, and restarts."""
        self._same_name_lifecycle(point_reads=False)

    def test_point_reads_mixed_reclaim_wake_restart_and_restore(self):
        self._same_name_lifecycle(point_reads=True)

    def _same_name_lifecycle(self, *, point_reads):
        with _OracleCluster(self, idle_timeout_ms=1000, economy_documents=True,
                            point_reads=point_reads) as cluster:
            # Create same-named Document collections ("accounts", "ledger") and KV keys on BOTH projects.
            for client in (cluster.ord_client, cluster.eco_client):
                client.document_create("accounts", {"fields": []})
                client.document_create("ledger", {"fields": []})
                client.document_insert("accounts", "1", {"kind": "doc", "table": "accounts", "rev": 1})
                client.document_insert("accounts", "i:8000000000000001", {"kind": "encoded-pk-lookalike", "v": 1})
                client.document_insert("ledger", "10", {"kind": "doc", "table": "ledger", "rev": 1})
                client.document_insert("ledger", "drop-me", {"kind": "temp"})
                client.document_delete("ledger", "drop-me")
                client.kv_put("accounts", b"kv-accounts-v1")
                client.kv_put("ledger", b"kv-ledger-v1")
                client.kv_put("1", b"kv-id-1")
                client.kv_put("i:8000000000000001", b"kv-encoded-pk-lookalike")
                client.kv_put("kv-deleted", b"gone")
                client.kv_delete("kv-deleted")

            # Create same-named SQL tables ("accounts", "ledger") in lockstep with sqlite3.
            cluster.exec_ddl(
                "CREATE TABLE accounts ("
                "id INTEGER PRIMARY KEY, "
                "owner VARCHAR(32) UNIQUE NOT NULL, "
                "tier TEXT NOT NULL DEFAULT 'free', "
                "active BOOLEAN NOT NULL DEFAULT TRUE"
                ")"
            )
            cluster.exec_ddl(
                "CREATE TABLE ledger ("
                "id INTEGER PRIMARY KEY, "
                "account_id INTEGER REFERENCES accounts(id) ON DELETE CASCADE ON UPDATE CASCADE, "
                "amount INTEGER NOT NULL CHECK (amount >= -1000), "
                "rate REAL, "
                "memo TEXT"
                ")"
            )

            cluster.exec_write(
                "INSERT INTO accounts (id, owner, tier, active) VALUES "
                "(1, 'ada', 'pro', TRUE), "
                "(2, 'bora', 'free', TRUE), "
                "(3, 'cem', 'pro', FALSE), "
                "(4, 'deniz', 'enterprise', TRUE)",
                expect_ok=True,
            )
            cluster.exec_write(
                "INSERT INTO ledger (id, account_id, amount, rate, memo) VALUES "
                "(10, 1, 250, 1.25, 'open'), "
                "(11, 1, -50, 0.5, 'fee'), "
                "(12, 2, 100, NULL, 'bonus'), "
                "(13, 3, 400, 2.0, NULL), "
                "(14, NULL, 75, 1.0, 'unattached')",
                expect_ok=True,
            )

            # Generate realistic churn across SQL, documents, and KV so economy_reclaim reclaims bytes.
            for round_idx in range(1, 7):
                payload = f"round-{round_idx}-" + ("x" * 180)
                cluster.exec_write(
                    "UPDATE ledger SET memo = ?, amount = ? WHERE id = 10",
                    (payload, 250 + round_idx),
                    expect_ok=True,
                )
                for client in (cluster.ord_client, cluster.eco_client):
                    client.document_replace(
                        "accounts", "1", {"kind": "doc", "table": "accounts", "rev": round_idx + 1}
                    )
                    client.kv_put("accounts", f"kv-accounts-r{round_idx}".encode() + b"Z" * 128)
            # Idle TLS sessions expire after one second even when the request
            # budget is longer. End each SQL burst before unrelated traffic.
            cluster._close_sessions()
            for idx in range(24):
                cluster.eco_client.kv_put(f"churn-{idx}", bytes([idx % 251]) * 256)
            for idx in range(0, 24, 2):
                cluster.eco_client.kv_delete(f"churn-{idx}")

            expected_accounts_doc_rev = [7]
            expected_kv_accounts = [b"kv-accounts-r6" + b"Z" * 128]
            expected_ledger_doc_rev = [1]

            def wait_closed(timeout=10.0):
                cluster._close_sessions()
                deadline = time.monotonic() + timeout
                while True:
                    statuses = [
                        cluster.ord_client.project_status()["storage"],
                        cluster.eco_client.project_status()["storage"],
                    ]
                    if statuses == ["closed", "closed"]:
                        return
                    self.assertLess(
                        time.monotonic(),
                        deadline,
                        f"projects did not close after idle_timeout_ms: {statuses}",
                    )
                    time.sleep(0.025)

            def verify_oracle_and_isolation(stage):
                # 1. Exact SQL parity: full tables, sorting, grouping, and joins.
                cluster.assert_query_equal(
                    "SELECT id, owner, tier, active FROM accounts ORDER BY id ASC",
                    bool_cols=(3,),
                )
                cluster.assert_query_equal(
                    "SELECT id, account_id, amount, rate, memo FROM ledger ORDER BY id ASC",
                )
                cluster.assert_query_equal(
                    "SELECT a.tier, COUNT(l.id) AS entry_cnt, SUM(l.amount) AS net_amt, "
                    "AVG(l.rate) AS avg_rate, MIN(a.active) AS min_active "
                    "FROM accounts a LEFT JOIN ledger l ON l.account_id = a.id "
                    "GROUP BY a.tier "
                    "ORDER BY net_amt DESC NULLS LAST, a.tier ASC",
                    bool_cols=(4,),
                )
                cluster.assert_query_equal(
                    "SELECT a.id, a.owner, l.id, l.amount "
                    "FROM accounts a FULL OUTER JOIN ledger l ON l.account_id = a.id "
                    "ORDER BY a.id ASC NULLS LAST, l.id ASC NULLS LAST",
                )

                cluster._close_sessions()
                # 2. Same-name Document and KV isolation on BOTH ordinary and economy.
                for name, client in (("ordinary", cluster.ord_client), ("economy", cluster.eco_client)):
                    self.assertEqual(
                        client.document_get("accounts", "1"),
                        {"kind": "doc", "table": "accounts", "rev": expected_accounts_doc_rev[0]},
                        f"{stage} ({name}): accounts doc 1 corrupted",
                    )
                    self.assertEqual(
                        client.document_get("accounts", "i:8000000000000001"),
                        {"kind": "encoded-pk-lookalike", "v": 1},
                        f"{stage} ({name}): lookalike doc corrupted",
                    )
                    self.assertEqual(
                        client.document_get("ledger", "10"),
                        {"kind": "doc", "table": "ledger", "rev": expected_ledger_doc_rev[0]},
                        f"{stage} ({name}): ledger doc 10 corrupted",
                    )
                    self.assertIsNone(client.document_get("ledger", "drop-me"))
                    self.assertIsNone(client.document_get("ledger", "11"))
                    self.assertEqual(client.kv_get("accounts"), expected_kv_accounts[0])
                    self.assertEqual(client.kv_get("ledger"), b"kv-ledger-v1")
                    self.assertEqual(client.kv_get("1"), b"kv-id-1")
                    self.assertEqual(client.kv_get("i:8000000000000001"), b"kv-encoded-pk-lookalike")
                    self.assertIsNone(client.kv_get("kv-deleted"))

                for idx in range(24):
                    if idx % 2 == 0:
                        self.assertIsNone(cluster.eco_client.kv_get(f"churn-{idx}"))
                    else:
                        self.assertEqual(cluster.eco_client.kv_get(f"churn-{idx}"), bytes([idx % 251]) * 256)

                # 3. economy_sql must never open a separate sql/records.log.
                self.assertFalse(
                    (cluster.data_root / "economy" / "sql" / "records.log").exists(),
                    f"{stage}: economy_sql unexpectedly opened separate sql/records.log",
                )

            # Stage 1: Baseline before reclaim.
            verify_oracle_and_isolation("baseline")

            # Stage 2: Grant-0 economy_reclaim (and verify ordinary rejects economy_reclaim).
            with self.assertRaisesRegex(ServerError, "^invalid_operation$"):
                cluster.ord_client.request({"op": "economy_reclaim", "grant_bytes": 0})
            reclaim1 = cluster.eco_client.request({"op": "economy_reclaim", "grant_bytes": 0})
            self.assertLess(reclaim1["new_bytes"], reclaim1["old_bytes"])
            self.assertEqual(
                cluster.eco_client.project_usage()["economy_data"]["used_bytes"],
                reclaim1["new_bytes"],
            )
            verify_oracle_and_isolation("post-reclaim-1")

            # Stage 3: Idle close and wake via SQL read + isolation check.
            wait_closed()
            verify_oracle_and_isolation("post-idle-wake")

            # Stage 4: Clean process restart #1, observe closed, wake and verify exact oracle.
            cluster.restart_server()
            self.assertEqual(cluster.ord_client.project_status()["storage"], "closed")
            self.assertEqual(cluster.eco_client.project_status()["storage"], "closed")
            verify_oracle_and_isolation("post-restart-1")

            # Stage 5: Post-restart SQL mutations (PK update cascade, delete cascade, insert) + doc/KV writes.
            cluster.exec_write("UPDATE accounts SET id = 100 WHERE id = 1", expect_ok=True)
            cluster.exec_write("DELETE FROM accounts WHERE id = 3", expect_ok=True)
            cluster.exec_write(
                "INSERT INTO ledger (id, account_id, amount, rate, memo) VALUES (20, 100, 999, 3.5, 'after-restart')",
                expect_ok=True,
            )
            for client in (cluster.ord_client, cluster.eco_client):
                client.document_replace("ledger", "10", {"kind": "doc", "table": "ledger", "rev": 2})
            expected_ledger_doc_rev[0] = 2

            verify_oracle_and_isolation("post-restart-1-mutations")

            # Stage 6: Second reclaim + process restart #2 + exact oracle verification.
            reclaim2 = cluster.eco_client.request({"op": "economy_reclaim", "grant_bytes": 0})
            self.assertLessEqual(reclaim2["new_bytes"], reclaim2["old_bytes"])
            verify_oracle_and_isolation("post-reclaim-2")

            cluster.restart_server()
            verify_oracle_and_isolation("post-restart-2")

            # Stage 7: Opt-in toggle — disabling economy_sql refuses SQL while keeping same-named
            # documents and KV intact; re-enabling economy_sql restores exact SQL oracle parity.
            config = json.loads(cluster.config_path.read_text())
            for project in config["projects"]:
                if project["id"] == "economy":
                    project["economy_sql"] = False
            cluster.config_path.write_text(json.dumps(config))
            cluster.restart_server()
            with self.assertRaisesRegex(ServerError, "^invalid_operation$"):
                cluster.eco_client.sql_read("SELECT id FROM accounts")
            self.assertEqual(
                cluster.eco_client.document_get("accounts", "1"),
                {"kind": "doc", "table": "accounts", "rev": expected_accounts_doc_rev[0]},
            )
            self.assertEqual(cluster.eco_client.kv_get("accounts"), expected_kv_accounts[0])

            for project in config["projects"]:
                if project["id"] == "economy":
                    project["economy_sql"] = True
            cluster.config_path.write_text(json.dumps(config))
            cluster.restart_server()
            verify_oracle_and_isolation("post-economy-sql-reenable")

            if point_reads:
                # Older configurations must read the same reclaimed files without
                # the new option. Reapply it for the rebuilt generation below.
                economy = next(p for p in config["projects"] if p["id"] == "economy")
                del economy["economy_point_reads"]
                cluster.config_path.write_text(json.dumps(config))
                cluster.restart_server()
                verify_oracle_and_isolation("default-reader-after-point-reads")
                economy["economy_point_reads"] = True
                cluster.config_path.write_text(json.dumps(config))

            # Restore only the witnessed log. A new managed index must recover
            # all three keyspaces without the original checkpoint or SQL files.
            self.assertEqual(cluster._stop_server(), 0)
            data = cluster.data_root / "economy" / "data"
            archive = cluster.root / "all-models.emda"
            key = cluster.root / "archive.key"
            key.write_bytes(os.urandom(32))
            key.chmod(0o600)

            def offline(*args):
                subprocess.run([cluster.binary, *args], check=True, umask=0o077, timeout=20)

            offline("encrypted-backup", data, archive, key)
            offline("encrypted-verify", archive, key, str(64 * 1024 * 1024))
            data.rename(cluster.root / "original-data")
            offline("encrypted-restore", archive, data, key)
            self.assertFalse((data / "checkpoint.selection").exists())
            offline("rebuild-economy-data", data)
            cluster.start_server()
            verify_oracle_and_isolation("restored-and-rebuilt")
            cluster.eco_client.sql("CREATE TABLE after_restore (id INTEGER PRIMARY KEY)")
            cluster.eco_client.sql("INSERT INTO after_restore VALUES (7)")
            cluster.restart_server()
            self.assertEqual(cluster.eco_client.sql_read("SELECT id FROM after_restore")["rows"], [[7]])
            verify_oracle_and_isolation("restored-after-write")

    def test_text_pk_3vl_scoped_filters_and_interleaved_reclaim_fuzz(self):
        """Compare TEXT PKs, 64-bit integer precision, 3VL NOT IN, row filters, and interleaved reclaim/restart fuzz."""
        scope = {
            "sql_tables": {"tenant_notes": "write"},
            "sql_row_filters": {
                "tenant_notes": {"column": "tenant", "equals": "t1", "allow_writes": True},
            },
        }
        with _OracleCluster(self, economy_documents=False, scoped_scope=scope) as cluster:
            # economy_documents=False must still reject document calls while allowing economy_sql + KV.
            with self.assertRaisesRegex(ServerError, "^invalid_operation$"):
                cluster.eco_client.document_create("blocked_col", {"fields": []})
            cluster.eco_client.kv_put("plain-kv", b"ok")
            self.assertEqual(cluster.eco_client.kv_get("plain-kv"), b"ok")

            # 1. TEXT primary keys with UTF-8 byte-order sorting, range scans, and PK moves.
            cluster.exec_ddl(
                "CREATE TABLE text_pk ("
                "k VARCHAR(64) PRIMARY KEY, "
                "n INTEGER, "
                "r REAL, "
                "flag BOOLEAN"
                ")"
            )
            big_exact = 1 << 53
            big_plus_one = (1 << 53) + 1
            seed_text_rows = [
                ("", -(1 << 63), -0.5, False),
                ("A", (1 << 63) - 1, 0.0, True),
                ("a", big_exact, float(big_exact), True),
                ("ab", big_plus_one, float(big_exact), False),
                ("z", None, 2.5, None),
                ("Ç", 0, -0.0, False),
                ("é", 2, 2.0, True),
                ("İpek", 10, 10.0, True),
                ("🚀", -7, None, False),
            ]
            for row in seed_text_rows:
                cluster.exec_write("INSERT INTO text_pk VALUES (?, ?, ?, ?)", row, expect_ok=True)

            # Exact 64-bit integer vs f64 comparison: (1<<53)+1 != float(1<<53), while (1<<53) == float(1<<53).
            cluster.assert_query_equal(
                "SELECT k, n, r, flag FROM text_pk WHERE n = ? ORDER BY k ASC",
                (float(big_exact),),
                bool_cols=(3,),
            )
            cluster.assert_query_equal(
                "SELECT k, n, r, flag FROM text_pk WHERE n > ? ORDER BY k ASC",
                (float(big_exact),),
                bool_cols=(3,),
            )
            cluster.assert_query_equal(
                "SELECT k, n, r, flag FROM text_pk WHERE k >= 'A' AND k < 'é' ORDER BY k DESC",
                bool_cols=(3,),
            )
            # TEXT primary-key move.
            cluster.exec_write("UPDATE text_pk SET k = 'aa', n = 42 WHERE k = 'ab'", expect_ok=True)
            cluster.assert_query_equal(
                "SELECT k, n, r, flag FROM text_pk",
                sqlite_statement="SELECT k, n, r, flag FROM text_pk ORDER BY k ASC",
                bool_cols=(3,),
            )

            # 2. 3VL IN / NOT IN edge cases (empty inner set vs inner set containing NULL).
            cluster.exec_ddl("CREATE TABLE probe (id INTEGER PRIMARY KEY, v INTEGER)")
            cluster.exec_ddl("CREATE TABLE empty_set (v INTEGER PRIMARY KEY)")
            cluster.exec_ddl("CREATE TABLE null_set (id INTEGER PRIMARY KEY, v INTEGER)")
            cluster.exec_write("INSERT INTO probe VALUES (1, 10), (2, 20), (3, NULL)", expect_ok=True)
            cluster.exec_write("INSERT INTO null_set VALUES (1, 10), (2, NULL)", expect_ok=True)
            for sql in (
                "SELECT id, v FROM probe WHERE v IN (SELECT v FROM empty_set) ORDER BY id ASC",
                "SELECT id, v FROM probe WHERE v NOT IN (SELECT v FROM empty_set) ORDER BY id ASC",
                "SELECT id, v FROM probe WHERE v IN (SELECT v FROM null_set) ORDER BY id ASC",
                "SELECT id, v FROM probe WHERE v NOT IN (SELECT v FROM null_set) ORDER BY id ASC",
                "SELECT id, v FROM probe WHERE NOT (v = 10) ORDER BY id ASC",
                "SELECT id, v FROM probe WHERE v = 10 OR v IS NULL ORDER BY id ASC",
            ):
                cluster.assert_query_equal(sql)

            # 3. Scoped SQL row filters on ordinary & economy_sql compared against sqlite3 WHERE tenant = 't1'.
            cluster.exec_ddl(
                "CREATE TABLE tenant_notes ("
                "tenant VARCHAR(16) NOT NULL, "
                "id INTEGER NOT NULL, "
                "body TEXT NOT NULL, "
                "PRIMARY KEY (tenant, id)"
                ")"
            )
            cluster.exec_write(
                "INSERT INTO tenant_notes VALUES ('t1', 1, 'one'), ('t2', 2, 'two'), ('t1', 3, 'three')",
                expect_ok=True,
            )
            ord_scoped = cluster.make_client("ordinary", "scoped")
            eco_scoped = cluster.make_client("economy", "scoped")
            # Cross-tenant insert & unauthorized table read refused on both.
            for scoped in (ord_scoped, eco_scoped):
                with self.assertRaisesRegex(ServerError, "^forbidden$"):
                    scoped.sql("INSERT INTO tenant_notes VALUES ('t2', 9, 'cross')")
                with self.assertRaisesRegex(ServerError, "^forbidden$"):
                    scoped.sql_read("SELECT id FROM probe")
            # Scoped insert + scoped update only affect tenant 't1'.
            self.assertEqual(
                ord_scoped.sql("INSERT INTO tenant_notes VALUES ('t1', 4, 'four')"),
                eco_scoped.sql("INSERT INTO tenant_notes VALUES ('t1', 4, 'four')"),
            )
            cluster.sqlite.execute("INSERT INTO tenant_notes VALUES ('t1', 4, 'four')")
            self.assertEqual(
                ord_scoped.sql("UPDATE tenant_notes SET body = 't1-updated' WHERE id >= 3"),
                eco_scoped.sql("UPDATE tenant_notes SET body = 't1-updated' WHERE id >= 3"),
            )
            cluster.sqlite.execute("UPDATE tenant_notes SET body = 't1-updated' WHERE tenant = 't1' AND id >= 3")
            cluster.sqlite.commit()

            ord_scoped_rows = ord_scoped.sql_read("SELECT id, body FROM tenant_notes ORDER BY id ASC")["rows"]
            eco_scoped_rows = eco_scoped.sql_read("SELECT id, body FROM tenant_notes ORDER BY id ASC")["rows"]
            lite_scoped_rows = [
                list(r)
                for r in cluster.sqlite.execute(
                    "SELECT id, body FROM tenant_notes WHERE tenant = 't1' ORDER BY id ASC"
                ).fetchall()
            ]
            self.assertEqual(ord_scoped_rows, eco_scoped_rows)
            self.assertEqual(ord_scoped_rows, lite_scoped_rows)
            cluster.assert_query_equal(
                "SELECT tenant, id, body FROM tenant_notes ORDER BY tenant ASC, id ASC",
            )

            # 4. EXPLAIN SELECT returns valid 4-column plan on both ordinary and economy_sql.
            for session in (cluster.ord_session, cluster.eco_session):
                plan = session.sql_read("EXPLAIN SELECT k, n FROM text_pk WHERE k = 'a'")
                self.assertEqual(plan["columns"], ["step", "table", "access", "detail"])
                self.assertGreaterEqual(len(plan["rows"]), 1)

            # 5. Interleaved 50-step deterministic state-machine fuzz across reclaim and restart.
            cluster.exec_ddl(
                "CREATE TABLE fuzz ("
                "id INTEGER PRIMARY KEY, "
                "u INTEGER UNIQUE, "
                "grp TEXT, "
                "val INTEGER CHECK (val IS NULL OR val >= -100), "
                "score REAL"
                ")"
            )
            rng = random.Random(0xE3DA_0055)
            fuzz_groups = ["g0", "g1", "g2", None]
            live_ids = set()

            def check_fuzz_oracle():
                cluster.assert_query_equal(
                    "SELECT id, u, grp, val, score FROM fuzz",
                    sqlite_statement="SELECT id, u, grp, val, score FROM fuzz ORDER BY id ASC",
                )
                cluster.assert_query_equal(
                    "SELECT grp, COUNT(*) AS cnt, COUNT(DISTINCT val) AS cdv, "
                    "SUM(val) AS sv, AVG(score) AS avgs "
                    "FROM fuzz GROUP BY grp",
                    sqlite_statement=(
                        "SELECT grp, COUNT(*) AS cnt, COUNT(DISTINCT val) AS cdv, "
                        "SUM(val) AS sv, AVG(score) AS avgs "
                        "FROM fuzz GROUP BY grp ORDER BY grp ASC NULLS FIRST"
                    ),
                )

            for step in range(50):
                action = rng.randrange(10)
                if action < 4 or not live_ids:
                    row_id = rng.randint(1, 35)
                    u_val = None if rng.random() < 0.3 else rng.randint(1, 30)
                    grp = rng.choice(fuzz_groups)
                    val = None if rng.random() < 0.2 else rng.randint(-105, 50)
                    score = None if rng.random() < 0.25 else rng.randint(-8, 8) / 2.0
                    ok, _ = cluster.exec_write(
                        "INSERT INTO fuzz VALUES (?, ?, ?, ?, ?)",
                        (row_id, u_val, grp, val, score),
                    )
                    if ok:
                        live_ids.add(row_id)
                elif action < 7:
                    target_id = rng.choice(sorted(live_ids))
                    if rng.random() < 0.3:
                        # Attempt scalar PK move.
                        new_id = rng.randint(1, 40)
                        ok, _ = cluster.exec_write(
                            "UPDATE fuzz SET id = ? WHERE id = ?",
                            (new_id, target_id),
                        )
                        if ok:
                            live_ids.discard(target_id)
                            live_ids.add(new_id)
                    else:
                        new_u = None if rng.random() < 0.35 else rng.randint(1, 30)
                        new_val = None if rng.random() < 0.2 else rng.randint(-105, 50)
                        cluster.exec_write(
                            "UPDATE fuzz SET u = ?, val = ? WHERE id = ?",
                            (new_u, new_val, target_id),
                        )
                elif action < 9:
                    target_id = rng.choice(sorted(live_ids))
                    ok, _ = cluster.exec_write("DELETE FROM fuzz WHERE id = ?", (target_id,))
                    if ok:
                        live_ids.discard(target_id)
                else:
                    check_fuzz_oracle()

                if step == 20:
                    cluster._close_sessions()
                    reclaim = cluster.eco_client.request({"op": "economy_reclaim", "grant_bytes": 0})
                    self.assertLessEqual(reclaim["new_bytes"], reclaim["old_bytes"])
                    check_fuzz_oracle()
                elif step == 35:
                    cluster.restart_server()
                    check_fuzz_oracle()

            # Final reclaim + restart + full verification of all tables in this cluster.
            cluster.eco_client.request({"op": "economy_reclaim", "grant_bytes": 0})
            cluster.restart_server()
            check_fuzz_oracle()
            cluster.assert_query_equal(
                "SELECT k, n, r, flag FROM text_pk ORDER BY k ASC",
                bool_cols=(3,),
            )
            cluster.assert_query_equal(
                "SELECT tenant, id, body FROM tenant_notes ORDER BY tenant ASC, id ASC",
            )


if __name__ == "__main__":
    unittest.main()
