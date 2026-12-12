"""Acceptance for `economy_sql` with `economy_documents` and KV behind the real TLS service at 64 MiB.

One file, three roles, built on `economy_documents_acceptance.py`:

  remote  (workstation)  copies the current working source into a new private lab
                         directory on a Linux Docker host over SSH, runs `host`
                         there, fetches the report and removes the lab.
  host    (Linux, root)  builds emda-server in a disposable container, runs it
                         alone in a container limited to 64 MiB without swap and
                         MALLOC_ARENA_MAX=2, samples its cgroup and restarts it.
  client  (container)    a separate SDK client process (Python 3.15 with
                         OpenSSL 3.5) driving KV, document and SQL operations.

Usage: python3 scripts/benchmarks/economy_sql_acceptance.py remote \\
           --ssh HOST --out benchmarks/results/<name>

KV keys, document ids and SQL `items` rows use the same names in one store.
Every write is applied to a per-row model only when acknowledged. A definite
server refusal leaves the model unchanged; any other failure accepts both the
old and attempted value and is counted separately. Nothing is retried. `busy`
is a graceful refusal and is counted per operation and phase. A later write that
fails only because an earlier write to the same row was refused is counted as a
follow-on. Every other error, any mismatch, any unknown outcome and any OOM
fails the run.

With `economy_sql` the server admits four transactions per project, which
document and SQL operations share. The bulk loads therefore run one dataset at
a time so the data under test is complete; updates and deletes run mixed.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tarfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

sys.dont_write_bytecode = True
import economy_documents_acceptance as base  # noqa: E402

docker = base.docker
canonical = base.canonical
timing = base.timing
PROJECT, COLLECTION, WORKERS = base.PROJECT, base.COLLECTION, base.WORKERS

CUSTOMERS, ORDERS, ITEMS, BIG = 32, 256, 128, 600
WIDE = [f"c{n:02}" for n in range(1, 13)]
ITEM_COLUMNS = ", ".join(["k", "rev", "grp", *WIDE])
DDL = [
    "CREATE TABLE items (k VARCHAR(16) PRIMARY KEY, rev INTEGER NOT NULL, grp INTEGER NOT NULL, "
    + ", ".join(f"{c} VARCHAR(512) NOT NULL" for c in WIDE) + ")",
    "CREATE TABLE customers (id INTEGER PRIMARY KEY, name VARCHAR(64) NOT NULL, "
    "region VARCHAR(16) NOT NULL)",
    "CREATE TABLE orders (tenant VARCHAR(16), id INTEGER, customer_id INTEGER NOT NULL, "
    "amount INTEGER NOT NULL, note VARCHAR(64) NOT NULL, PRIMARY KEY (tenant, id))",
    "CREATE TABLE big (id INTEGER PRIMARY KEY, v VARCHAR(16) NOT NULL)",
]
POINT = {
    "items": f"SELECT {ITEM_COLUMNS} FROM items WHERE k = ?",
    "customers": "SELECT id, name, region FROM customers WHERE id = ?",
    "orders": "SELECT tenant, id, customer_id, amount, note FROM orders WHERE tenant = ? AND id = ?",
    "big": "SELECT id, v FROM big WHERE id = ?",
}
QUERIES = {
    "wide_order_by": "SELECT k, rev, grp, c01, c02, c03, c04, c05, c06 FROM items "
                     "ORDER BY grp DESC, k LIMIT 64",
    "group_by": "SELECT customer_id, COUNT(*), SUM(amount) FROM orders "
                "GROUP BY customer_id ORDER BY customer_id",
    "join": "SELECT customers.name, orders.id, orders.amount FROM customers JOIN orders "
            "ON customers.id = orders.customer_id WHERE orders.id < 64 ORDER BY orders.id",
    "join_group_by": "SELECT customers.region, COUNT(*), SUM(orders.amount) FROM customers "
                     "JOIN orders ON customers.id = orders.customer_id WHERE orders.id < 128 "
                     "GROUP BY customers.region ORDER BY customers.region",
}
SCOPES = {
    "tenant": ("write", {"sql_tables": {"orders": "write"}, "sql_row_filters": {
        "orders": {"column": "tenant", "equals": "red", "allow_writes": True}}}),
    "sql-reader": ("read", {"sql_tables": {"customers": "read", "orders": "read"}}),
    "doc-reader": ("read", {"document_collections": {COLLECTION: "read"}}),
    "kv-writer": ("write", {"kv_prefixes": {"r000": "write"}}),
}


def item_row(i, rev, key=None):
    wide = [(hashlib.sha256(f"s{i}:{rev}:{c}".encode()).hexdigest() * 8)[:500] for c in WIDE]
    return [key or f"r{i:05}", rev, i % 7, *wide]


def tenant(i):
    return "red" if i % 2 == 0 else "blue"


def order_row(i, note):
    return [tenant(i), i, i % CUSTOMERS, i * 7 % 1000, note]


def customer_row(i):
    return [i, f"müşteri {i} ğüş", f"region-{i % 4}"]


def big_row(i):
    return [i, f"v{i:05}"]


def row_key(table, row):
    if table == "orders":
        return f"orders/{row[0]}/{row[1]}"
    return f"{table}/{row[0]}"


def point_params(key):
    table, *parts = key.split("/")
    if table == "items":
        return table, parts
    if table == "orders":
        return table, [parts[0], int(parts[1])]
    return table, [int(parts[0])]


def insert(table, rows):
    marks = "(" + ",".join("?" * len(rows[0])) + ")"
    return ("sql", f"insert_{table}", (f"INSERT INTO {table} VALUES " + ",".join([marks] * len(rows)),
            [v for row in rows for v in row]), {row_key(table, r): r for r in rows})


def batched(table, rows, size):
    return [insert(table, rows[at:at + size]) for at in range(0, len(rows), size)]


def update_item(i, rev):
    row = item_row(i, rev)
    assignments = ", ".join(f"{c} = ?" for c in ["rev", *WIDE])
    return ("sql", "update_items", (f"UPDATE items SET {assignments} WHERE k = ?",
            [rev, *row[3:], row[0]]), {row_key("items", row): row})


def update_order(i, note):
    row = order_row(i, note)
    return ("sql", "update_orders", ("UPDATE orders SET note = ? WHERE tenant = ? AND id = ?",
            [note, tenant(i), i]), {row_key("orders", row): row})


def sql_workload(rounds):
    load = (batched("customers", [customer_row(i) for i in range(CUSTOMERS)], 32)
            + batched("orders", [order_row(i, "n0") for i in range(ORDERS)], 32)
            + batched("items", [item_row(i, 0) for i in range(ITEMS)], 16)
            + batched("big", [big_row(i) for i in range(BIG)], 32))
    yield "load", load
    for rev in range(1, rounds + 1):
        ops = []
        for i in range(ORDERS):
            ops.append(update_order(i, f"n{rev}-{i}"))
            if i < ITEMS:
                ops.append(update_item(i, rev))
        yield f"churn{rev}", ops
    final = []
    for i in range(ITEMS):
        if i % 5 == 0:
            final.append(("sql", "delete_items", ("DELETE FROM items WHERE k = ?", [f"r{i:05}"]),
                          {f"items/r{i:05}": None}))
        if i % 25 == 0:  # reuse a deleted primary key
            final.append(insert("items", [item_row(i, 999)]))
    for i in range(0, ORDERS, 7):
        final.append(("sql", "delete_orders", ("DELETE FROM orders WHERE tenant = ? AND id = ?",
                      [tenant(i), i]), {f"orders/{tenant(i)}/{i}": None}))
    yield "delete", final


def expected_queries(rows):
    """Exact answers of QUERIES computed from the model rows."""
    live = lambda table: [r for k, r in rows.items()
                          if r is not None and k.startswith(table + "/")]
    items = sorted(live("items"), key=lambda r: (-r[2], r[0]))[:64]
    orders = sorted(live("orders"), key=lambda r: r[1])
    customers = {r[0]: r for r in live("customers")}
    groups, regions = {}, {}
    for o in orders:
        g = groups.setdefault(o[2], [o[2], 0, 0])
        g[1] += 1
        g[2] += o[3]
        if o[1] < 128 and o[2] in customers:
            region = customers[o[2]][2]
            r = regions.setdefault(region, [region, 0, 0])
            r[1] += 1
            r[2] += o[3]
    return {
        "wide_order_by": [r[:9] for r in items],
        "group_by": [groups[k] for k in sorted(groups)],
        "join": [[customers[o[2]][1], o[1], o[3]] for o in orders
                 if o[1] < 64 and o[2] in customers],
        "join_group_by": [regions[k] for k in sorted(regions)],
    }


class Run(base.Run):
    def __init__(self, args):
        super().__init__(args)
        self.tokens = json.loads((self.lab / "client.json").read_text())["scoped"]
        self.model.setdefault("sql", {})
        self.mismatches = []
        self.reads = {}
        self.refused_rows = set()

    def scoped(self, name):
        return self.sdk.Client(host="127.0.0.1", port=self.port, server_name="localhost",
                               project=PROJECT, credential=name, token=self.tokens[name],
                               ca_file=str(self.lab / "cert.pem"), timeout=20)

    def count(self, table, name):
        with self.lock:
            table[name] = table.get(name, 0) + 1

    def failure_name(self, operation, error):
        return f"{operation}:{type(error).__name__}:{getattr(error, 'code', '')}"

    def send(self, session, op, latencies):
        """Send one write once. Returns the session to reuse, or None."""
        kind, label, key, new = op
        operation = f"sql_{label}" if kind == "sql" else f"{kind}_{label}"
        changes = new if kind == "sql" else {key: new}
        with self.lock:
            tainted = any(f"{kind}/{row}" in self.refused_rows for row in changes)
        began = time.perf_counter()
        try:
            if session is None:
                session = self.client().open_session()
            if kind == "sql":
                result = session.sql(*key)
                if result.get("rows") != len(changes):
                    if tainted and result.get("rows") == 0:
                        # The row was never written; nothing to apply.
                        self.count(self.errors, f"{operation}:FollowOn:affected_0")
                        changes = {}
                    else:
                        with self.lock:
                            self.mismatches.append(f"{operation}: affected {result.get('rows')}")
            elif kind == "kv":
                if label == "delete":
                    session.kv_delete(key)
                else:
                    session.kv_put(key, bytes.fromhex(new))
            elif label == "delete":
                session.document_delete(COLLECTION, key)
            else:
                getattr(session, "document_" + label)(COLLECTION, key, new)
        except Exception as error:  # recorded, never retried
            definite = isinstance(error, self.sdk.ServerError) and error.code in base.DEFINITE
            follow_on = tainted and definite and error.code in (
                "not_found", "invalid_operation", "conflict")
            self.count(self.errors, f"{operation}:FollowOn:{error.code}" if follow_on
                       else self.failure_name(operation, error))
            never_sent = isinstance(error, self.sdk.ConnectError)
            with self.lock:
                if definite or never_sent:
                    self.outcomes["refused"] += 1
                    self.refused_rows.update(f"{kind}/{row}" for row in changes)
                else:
                    self.outcomes["unknown"] += 1
                    for row, value in changes.items():
                        self.model["unknown"].setdefault(
                            f"{kind}/{row}", [self.model[kind].get(row)]).append(value)
            if not definite and session is not None:
                session.close()
                session = None
        else:
            with self.lock:
                self.outcomes["acknowledged"] += 1
                for row, value in changes.items():
                    self.model[kind][row] = value
                    self.model["unknown"].pop(f"{kind}/{row}", None)
        with self.lock:
            latencies.setdefault(operation, []).append(time.perf_counter() - began)
        return session

    def drive(self, label, queues, sql_ops=(), pace=0.0, reader=False):
        """KV/document queues per worker, one SQL writer and optionally one SQL reader."""
        latencies, done = {}, threading.Event()
        before = dict(self.errors)

        def work(queue, delay=0.0):
            session = None
            try:
                for op in queue:
                    session = self.send(session, op, latencies)
                    if delay:
                        time.sleep(delay)
            finally:
                if session is not None:
                    session.close()

        def read():
            # Order amounts, customers and the number of items do not change while
            # this runs, so joins and groups are exact; wide rows are checked for
            # order and for being one whole revision.
            with self.lock:
                static = dict(self.model["sql"])
            expected = expected_queries(static)
            wide_rows = len(expected["wide_order_by"])
            session, names, turn = None, list(QUERIES), 0
            while not done.is_set():
                name = names[turn % len(names)]
                turn += 1
                began = time.perf_counter()
                try:
                    if session is None:
                        session = self.client().open_session()
                    rows = session.sql_read(QUERIES[name])["rows"]
                except Exception as error:
                    self.count(self.errors, self.failure_name("sql_read_" + name, error))
                    if not isinstance(error, self.sdk.ServerError):
                        if session is not None:
                            session.close()
                        session = None
                else:
                    if name == "wide_order_by":
                        good = (len(rows) == wide_rows
                                and rows == sorted(rows, key=lambda r: (-r[2], r[0]))
                                and all(r == item_row(int(r[0][1:]), r[1])[:9] for r in rows))
                    else:
                        good = rows == expected[name]
                    self.count(self.reads, name)
                    with self.lock:
                        if not good:
                            self.mismatches.append(f"concurrent {name}")
                        latencies.setdefault("sql_read_" + name, []).append(
                            time.perf_counter() - began)
                if session is not None and turn % 4000 == 0:
                    session.close()
                    session = None
                time.sleep(0.04)
            if session is not None:
                session.close()

        began = time.monotonic()
        with ThreadPoolExecutor(WORKERS + 2) as pool:
            writers = [pool.submit(work, queue) for queue in queues]
            writers.append(pool.submit(work, sql_ops, pace))
            reading = pool.submit(read) if reader else None
            try:
                for future in writers:
                    future.result()
            finally:
                done.set()
            if reading is not None:
                reading.result()
        result = timing(label, latencies, time.monotonic() - began)
        result["errors"] = {k: n - before.get(k, 0) for k, n in sorted(self.errors.items())
                            if n != before.get(k, 0)}
        return result

    def verify_sql(self):
        rows = self.model["sql"]
        mismatches, latencies = [], {}
        began = time.monotonic()
        session = self.client().open_session()

        def read(label, statement, params=()):
            nonlocal session
            started = time.perf_counter()
            try:
                result = session.sql_read(statement, params)["rows"]
            except Exception as error:
                self.count(self.errors, self.failure_name("sql_verify_" + label, error))
                mismatches.append(f"{label} {params}: read_failed")
                session.close()
                session = self.client().open_session()
                return None
            latencies.setdefault("sql_" + label, []).append(time.perf_counter() - started)
            return result

        try:
            for key, expected in rows.items():
                table, params = point_params(key)
                actual = read("point_" + table, POINT[table], params)
                accept = self.model["unknown"].get(f"sql/{key}", [expected])
                if actual is not None and canonical(actual) not in [
                        canonical([] if v is None else [v]) for v in accept]:
                    mismatches.append(key)
            unknown = any(k.startswith("sql/") for k in self.model["unknown"])
            if not unknown:
                for table in ("items", "customers", "orders"):
                    live = sum(1 for k, v in rows.items()
                               if v is not None and k.startswith(table + "/"))
                    actual = read("count_" + table, f"SELECT COUNT(*) FROM {table}")
                    if actual is not None and actual != [[live]]:
                        mismatches.append(f"count {table}: {actual} != {live}")
                expected = expected_queries(rows)
                for name, statement in QUERIES.items():
                    actual = read(name, statement)
                    if actual is not None and canonical(actual) != canonical(expected[name]):
                        mismatches.append(name)
        finally:
            session.close()
        result = timing("verify_sql", latencies, time.monotonic() - began)
        result.update(checked_rows=len(rows), aggregate_queries_skipped=unknown,
                      mismatches=len(mismatches), examples=mismatches[:10],
                      expected_deletes=sum(1 for v in rows.values() if v is None))
        return result

    def verify_all(self):
        return {"verify": self.verify(), "verify_sql": self.verify_sql()}

    def outcome(self, call):
        try:
            call()
        except self.sdk.ServerError as error:
            return error.code
        except Exception as error:
            return type(error).__name__
        return "ACCEPTED"

    def refusals(self, admin):
        columns = ", ".join(f"c{n} INTEGER" for n in range(16))
        live_order = next(v for k, v in self.model["sql"].items()
                          if v is not None and k.startswith("orders/"))
        cases = {
            "result_over_64_rows": ({"limit"}, lambda: admin.sql_read("SELECT id FROM orders")),
            "sort_over_128_rows": ({"limit"}, lambda: admin.sql_read(
                "SELECT id, note FROM orders ORDER BY note")),
            "visited_over_512_rows": ({"limit"}, lambda: admin.sql_read(
                "SELECT id FROM big WHERE v = 'absent'")),
            "join_visited_over_512": ({"limit"}, lambda: admin.sql_read(
                "SELECT big.id FROM customers JOIN big ON customers.name = big.v")),
            "groups_over_128": ({"limit"}, lambda: admin.sql_read(
                "SELECT id, COUNT(*) FROM orders GROUP BY id")),
            "response_over_frame": ({"limit"}, lambda: admin.sql_read(
                f"SELECT {ITEM_COLUMNS} FROM items ORDER BY k LIMIT 64")),
            "insert_over_32_rows": ({"limit"}, lambda: admin.sql(*insert(
                "big", [big_row(i) for i in range(1000, 1033)])[2])),
            "update_over_32_rows": ({"limit"}, lambda: admin.sql("UPDATE orders SET note = 'x'")),
            "delete_over_32_rows": ({"limit"}, lambda: admin.sql("DELETE FROM orders")),
            "text_over_512_bytes": ({"limit", "invalid_operation"}, lambda: admin.sql(
                "UPDATE items SET c01 = ? WHERE k = ?", ["x" * 513, "r00001"])),
            "table_over_16_columns": ({"limit", "invalid_operation"}, lambda: admin.sql(
                f"CREATE TABLE wider (id INTEGER PRIMARY KEY, {columns})")),
            "create_index": ({"invalid_operation"}, lambda: admin.sql(
                "CREATE INDEX by_note ON orders(note)")),
            "drop_table": ({"invalid_operation"}, lambda: admin.sql("DROP TABLE big")),
            "duplicate_primary_key": ({"conflict", "invalid_operation"}, lambda: admin.sql(
                "INSERT INTO orders VALUES (?,?,?,?,?)", live_order)),
            "dml_through_sql_read": ({"invalid_operation"}, lambda: admin.sql_read(
                "DELETE FROM big")),
            "reclaim_grant_1": ({"limit"}, lambda: admin.request(
                {"op": "economy_reclaim", "grant_bytes": 1})),
        }
        result = {}
        for name, (expected, call) in cases.items():
            code = self.outcome(call)
            result[name] = {"code": code, "ok": code in expected}
        return result

    def scoped_access(self, tag):
        """Positive results are compared to the model; the rest must be refused."""
        rows = self.model["sql"]
        live = lambda table: [r for k, r in rows.items()
                              if r is not None and k.startswith(table + "/")]
        tenant_c, reader, docs, kv_c = (self.scoped(n) for n in SCOPES)
        result = {}

        def allowed(name, call, expected):
            try:
                actual = call()
            except Exception as error:
                result[name] = {"code": getattr(error, "code", type(error).__name__), "ok": False}
            else:
                result[name] = {"code": "ACCEPTED", "ok": canonical(actual) == canonical(expected)}

        def refused(name, call):
            code = self.outcome(call)
            result[name] = {"code": code, "ok": code == "forbidden"}

        red = lambda: [[r[0], r[1], r[4]] for r in sorted(live("orders"), key=lambda r: r[1])
                       if r[0] == "red" and r[1] < 120]
        scan = "SELECT tenant, id, note FROM orders WHERE id < 120 ORDER BY id"
        allowed("tenant_sees_only_red", lambda: tenant_c.sql_read(scan)["rows"], red())
        changed = [r for r in live("orders") if r[0] == "red" and r[1] < 32]
        code = self.outcome(lambda: tenant_c.sql(
            "UPDATE orders SET note = ? WHERE id < 32", [f"tenant-{tag}"]))
        result["tenant_update"] = {"code": code, "ok": code == "ACCEPTED"}
        if code == "ACCEPTED":
            for r in changed:
                rows[row_key("orders", r)] = [*r[:4], f"tenant-{tag}"]
        refused("tenant_insert_other_tenant", lambda: tenant_c.sql(
            "INSERT INTO orders VALUES ('blue', 5001, 1, 1, 'no')"))
        refused("tenant_select_items", lambda: tenant_c.sql_read("SELECT k FROM items LIMIT 1"))
        refused("tenant_join", lambda: tenant_c.sql_read(QUERIES["join"]))
        refused("tenant_document_get", lambda: tenant_c.document_get(COLLECTION, "r00001"))
        refused("tenant_kv_get", lambda: tenant_c.kv_get("r00001"))
        allowed("sql_reader_join", lambda: reader.sql_read(QUERIES["join"])["rows"],
                expected_queries(rows)["join"])
        refused("sql_reader_items", lambda: reader.sql_read("SELECT k FROM items LIMIT 1"))
        refused("sql_reader_update", lambda: reader.sql(
            "UPDATE orders SET note = 'no' WHERE id = 1"))
        refused("sql_reader_document_get", lambda: reader.document_get(COLLECTION, "r00001"))
        allowed("doc_reader_get", lambda: docs.document_get(COLLECTION, "r00001"),
                self.model["doc"]["r00001"])
        refused("doc_reader_same_named_sql", lambda: docs.sql_read("SELECT k FROM items LIMIT 1"))
        refused("doc_reader_kv_get", lambda: docs.kv_get("r00001"))
        refused("doc_reader_delete", lambda: docs.document_delete(COLLECTION, "r00001"))
        allowed("kv_writer_get", lambda: kv_c.kv_get("r00001").hex(), self.model["kv"]["r00001"])
        refused("kv_writer_outside_prefix", lambda: kv_c.kv_get("r01001"))
        refused("kv_writer_same_named_sql", lambda: kv_c.sql_read(POINT["items"], ["r00001"]))
        refused("kv_writer_document_get", lambda: kv_c.document_get(COLLECTION, "r00001"))
        refused("kv_writer_reclaim", lambda: kv_c.request(
            {"op": "economy_reclaim", "grant_bytes": 0}))
        return result

    def same_name_read(self, which, client):
        """One read of r00001 in one of the three datasets: ok, WRONG or a code."""
        try:
            if which == "doc":
                good = client.document_get(COLLECTION, "r00001") == self.model["doc"]["r00001"]
            elif which == "kv":
                good = client.kv_get("r00001").hex() == self.model["kv"]["r00001"]
            else:
                good = client.sql_read(POINT["items"], ["r00001"])["rows"] \
                    == [self.model["sql"]["items/r00001"]]
        except self.sdk.ServerError as error:
            return error.code
        except Exception as error:
            return type(error).__name__
        return "ok" if good else "WRONG"

    def concurrent_wake(self):
        def one(n):
            which = ("sql", "doc", "kv")[n % 3]
            return which + ":" + self.same_name_read(which, self.client())

        began = time.monotonic()
        with ThreadPoolExecutor(9) as pool:
            results = list(pool.map(one, range(9)))
        return {"seconds": round(time.monotonic() - began, 3),
                "results": {r: results.count(r) for r in sorted(set(results))}}

    def reclaim(self, admin):
        done, seen = threading.Event(), {}

        def probe():
            while not done.is_set():
                for which in ("sql", "doc", "kv"):
                    self.count(seen, which + ":" + self.same_name_read(which, self.client()))
                time.sleep(0.01)

        thread = threading.Thread(target=probe)
        thread.start()
        time.sleep(0.1)
        began = time.monotonic()
        try:
            result = admin.request({"op": "economy_reclaim", "grant_bytes": 0})
        except Exception as error:
            result = {"error": str(getattr(error, "code", type(error).__name__))}
        seconds = round(time.monotonic() - began, 3)
        time.sleep(0.1)
        done.set()
        thread.join()
        return {"result": result, "seconds": seconds, "reads_during": dict(sorted(seen.items()))}


def client_main(args):
    run = Run(args)
    report = {}
    admin = run.client()
    if args.phase == "write":
        admin.document_create(COLLECTION, base.SCHEMA)
        for statement in DDL:
            admin.sql(statement)
        sql = dict(sql_workload(args.rounds))
        report["phases"] = [run.drive("sql_load", [], sql["load"])]
        for label, queues in base.workload(args.records, args.rounds):
            churn = label.startswith("churn")
            report["phases"].append(run.drive(label, queues,
                                              [] if label == "load" else sql[label],
                                              pace=0.03 if churn else 0.0, reader=churn))
        report["concurrent_reads_ok"] = run.reads
        report["refusals"] = run.refusals(admin)
        report["scoped"] = run.scoped_access("write")
        report.update(run.verify_all())
        report["usage_before_reclaim"] = admin.project_usage().get("economy_data")
    elif args.phase == "reclaim":
        report.update(run.reclaim(admin))
        report["usage_after"] = admin.project_usage().get("economy_data")
        report.update(run.verify_all())
    else:  # idle wake, or first requests after a restart
        if args.phase == "idle":
            deadline = time.monotonic() + 30
            while admin.project_status()["storage"] != "closed" and time.monotonic() < deadline:
                time.sleep(0.05)
        report["storage_before_wake"] = admin.project_status()["storage"]
        report["wake"] = run.concurrent_wake()
        report.update(run.verify_all())
        if args.phase != "idle":
            key = f"after-{args.phase}"
            report["writes"] = run.drive(
                "post_restart",
                [[("doc", "insert", key, base.doc(1, 2)), ("kv", "put", key, base.kv(1, 2))]],
                [insert("items", [item_row(1, 2, key)])])
            report["scoped"] = run.scoped_access(args.phase)
            report["verify_after_write"] = run.verify()
            report["verify_sql_after_write"] = run.verify_sql()
    report["write_outcomes"] = run.outcomes
    report["errors"] = dict(sorted(run.errors.items()))
    report["value_mismatches"] = run.mismatches[:20]
    run.path.write_text(json.dumps(run.model))
    print("CLIENT " + json.dumps(report))


# ------------------------------------------------------------------ host role

class Server(base.Server):
    def __init__(self, lab, tag):
        self.name = f"{lab.name}-{tag}".replace(".", "-")
        self.container = docker(
            "run", "-d", "--name", self.name, "--memory=64m", "--memory-swap=64m", "--cpus=2",
            "--network", "host", "-e", "MALLOC_ARENA_MAX=2", "-e", "EMDA_PROBE_DELTA_TIMELINE=1",
            "-v", f"{lab}:/lab", SERVER_IMAGE, "/lab/emda-server", "/lab/server.json")
        deadline = time.monotonic() + 30
        while True:
            ready = [line for line in docker("logs", self.container).splitlines()
                     if line.startswith("READY 127.0.0.1:")]
            if ready:
                break
            if time.monotonic() > deadline:
                raise RuntimeError("server not ready: " + docker("logs", self.container)[-2000:])
            time.sleep(0.05)
        self.port = int(ready[0].rsplit(":", 1)[1])
        pid = docker("inspect", "--format", "{{.State.Pid}}", self.container)
        environment = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        self.verified = {"malloc_arena_max_2": b"MALLOC_ARENA_MAX=2" in environment}
        self.sampler = base.Sampler(self.container, lab / "projects" / PROJECT / "data")

    def stop(self, kill=False):
        return {**super().stop(kill), **self.verified}


SERVER_IMAGE = base.SERVER_IMAGE


def host_main(args):
    lab = args.lab.resolve()
    os.chmod(lab, 0o700)
    name = lab.name.replace(".", "-")
    report = {"label": "economy_sql + economy_documents + KV acceptance, 64 MiB, no swap",
              "status": "incomplete", "records": args.records, "rounds": args.rounds,
              "sql_rows": {"items": ITEMS, "customers": CUSTOMERS, "orders": ORDERS, "big": BIG},
              "client_workers": {"kv_document": WORKERS, "sql_writer": 1, "sql_reader": 1},
              "kernel": os.uname().release, "cpus_host": os.cpu_count(),
              "limits": {"memory": "64m", "memory_swap": "64m", "cpus": 2,
                         "MALLOC_ARENA_MAX": "2"}}
    pulled = [image for image in (base.BUILD_IMAGE, base.SERVER_IMAGE, base.CLIENT_IMAGE)
              if subprocess.run(["docker", "image", "inspect", image],
                                capture_output=True).returncode != 0]
    server = None
    try:
        for image in pulled:
            docker("pull", "-q", image, timeout=300)
        began = time.monotonic()
        build = docker(
            "run", "--rm", "--name", f"{name}-build", "-v", f"{lab}:/lab", "-w", "/lab/src-copy",
            "-e", "CARGO_HOME=/lab/cargo", "-e", "CARGO_TARGET_DIR=/lab/target", base.BUILD_IMAGE,
            "sh", "-c", "rustc -V && cargo build --release --locked --features server "
                        "--bin emda-server 2>&1 | tail -40", timeout=600)
        report["build"] = {"seconds": round(time.monotonic() - began, 1),
                           "rustc": build.splitlines()[0], "profile": "release"}
        if not (lab / "target/release/emda-server").exists():
            raise RuntimeError("build failed: " + build[-2500:])
        binary = (lab / "target/release/emda-server").read_bytes()
        (lab / "emda-server").write_bytes(binary)
        os.chmod(lab / "emda-server", 0o700)
        report["binary_sha256"] = hashlib.sha256(binary).hexdigest()

        # Same certificate shape as sdk/python/test_emda_db.py.
        (lab / "tls.cnf").write_text(
            "[req]\ndistinguished_name=dn\nprompt=no\nx509_extensions=extensions\n"
            "[dn]\nCN=localhost\n[extensions]\nsubjectAltName=DNS:localhost\n"
            "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
            "extendedKeyUsage=serverAuth\n")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-config", lab / "tls.cnf", "-keyout", lab / "key.pem",
                        "-out", lab / "cert.pem"], check=True, capture_output=True)
        (lab / "projects").mkdir(mode=0o700)
        tokens = {who: secrets.token_hex(32) for who in ("owner", *SCOPES)}
        (lab / "client.json").write_text(json.dumps(
            {"token": tokens["owner"], "scoped": {k: tokens[k] for k in SCOPES}}))
        credentials = []
        for who, token in tokens.items():
            role, scope = SCOPES.get(who, ("admin", None))
            entry = {"id": who, "role": role, "expires_unix_seconds": 4102444800,
                     "token_sha256": hashlib.sha256(bytes.fromhex(token)).hexdigest()}
            if scope:
                entry["scope"] = scope
            credentials.append(entry)
        project = {
            "id": PROJECT, "max_in_flight": 16, "idle_timeout_ms": 2000,
            "max_live_keys_per_store": 2048, "data_log_bytes": 256 << 10,
            "sql_log_bytes": 64 << 10, "economy_data_bytes": 64 << 20,
            "economy_documents": True, "economy_sql": True, "credentials": credentials,
        }
        (lab / "server.json").write_text(json.dumps({
            "bind": "127.0.0.1:0", "data_root": "/lab/projects", "tls_cert": "/lab/cert.pem",
            "tls_key": "/lab/key.pem", "max_connections": 32, "max_concurrent_wakes": 4,
            "max_queued_wakes": 8, "timeout_ms": 15000, "projects": [project]}))
        report["server_project"] = {k: v for k, v in project.items() if k != "credentials"}
        report["credential_scopes"] = {k: {"role": v[0], **v[1]} for k, v in SCOPES.items()}

        def client(phase):
            output = docker(
                "run", "--rm", "--name", f"{name}-client-{phase}", "--network", "host",
                "-e", "PYTHONDONTWRITEBYTECODE=1", "-v", f"{lab}:/lab", base.CLIENT_IMAGE,
                "python", "/lab/harness.py", "client", "--lab", "/lab", "--sdk",
                "/lab/src-copy/sdk/python", "--port", server.port, "--phase", phase,
                "--records", args.records, "--rounds", args.rounds, timeout=420)
            line = [l for l in output.splitlines() if l.startswith("CLIENT ")][-1]
            return json.loads(line[7:])

        report["servers"] = []
        server = Server(lab, "server1")
        for phase in ("write", "reclaim", "idle"):
            report[phase] = client(phase)
        report["servers"].append(server.stop())
        server = Server(lab, "server2")
        report["restart_graceful"] = client("restart")
        report["servers"].append(server.stop(kill=True))
        server = Server(lab, "server3")
        report["restart_after_kill"] = client("kill")
        report["servers"].append(server.stop())
        server = None
        report["sql_store_file_created"] = (lab / "projects" / PROJECT / "sql/records.log").exists()
        report["failures"] = failures(report)
        report["status"] = "fail" if report["failures"] else "pass"
    except BaseException as error:
        detail = getattr(error, "output", None)
        report["harness_error"] = f"{type(error).__name__}: {str(detail or error)[-3000:]}"
        if server is not None:
            try:
                report.setdefault("servers", []).append(server.stop(kill=True))
            except Exception as cleanup:
                report["cleanup_error"] = type(cleanup).__name__
    finally:
        for container in docker("ps", "-aq", "--filter", f"name=^{name}-").split():
            docker("rm", "-f", container)
        # Tags are shared with other builds on the host.
        report["images_pulled"] = pulled
    print("REPORT " + json.dumps(report).replace(str(lab), "<lab>"))


def failures(report):
    found = []
    for phase in ("write", "reclaim", "idle", "restart_graceful", "restart_after_kill"):
        part = report[phase]
        for key in ("verify", "verify_sql", "verify_after_write", "verify_sql_after_write"):
            if part.get(key, {}).get("mismatches"):
                found.append(f"{phase}: {part[key]['mismatches']} {key} mismatches")
        unexpected = {k: n for k, n in part["errors"].items()
                      if not k.endswith(":ServerError:busy") and ":FollowOn:" not in k}
        if unexpected:
            found.append(f"{phase}: client errors {unexpected}")
        if part["value_mismatches"]:
            found.append(f"{phase}: value mismatches {part['value_mismatches'][:5]}")
        if part["write_outcomes"]["unknown"]:
            found.append(f"{phase}: {part['write_outcomes']['unknown']} unknown write outcomes")
        for group in ("refusals", "scoped"):
            for check, result in part.get(group, {}).items():
                if not result["ok"]:
                    found.append(f"{phase}: {group} {check} -> {result['code']}")
        for group in ("wake", "reads_during"):
            results = part.get(group, {})
            results = results.get("results", results)
            bad = {k: n for k, n in results.items() if k.split(":", 1)[1] not in ("ok", "busy")}
            if bad:
                found.append(f"{phase}: {group} {bad}")
            if group in part and not any(k.endswith(":ok") for k in results):
                found.append(f"{phase}: {group} never succeeded")
    for name in QUERIES:
        if not report["write"]["concurrent_reads_ok"].get(name):
            found.append(f"no concurrent {name} succeeded")
    if "error" in report["reclaim"]["result"]:
        found.append(f"grant-0 reclaim failed: {report['reclaim']['result']['error']}")
    if report["idle"]["storage_before_wake"] != "closed":
        found.append("idle close not observed")
    for number, server in enumerate(report["servers"], 1):
        cgroup = server["cgroup"]
        if cgroup.get("oom") or cgroup.get("oom_kill") or server["oom_killed_flag"] == "true":
            found.append(f"server{number}: OOM")
        if cgroup.get("memory_max_mib") != 64 or cgroup.get("swap_max_mib") != 0:
            found.append(f"server{number}: memory limit not verified")
        if not server["malloc_arena_max_2"]:
            found.append(f"server{number}: MALLOC_ARENA_MAX not verified")
        if server["stop"] == "graceful" and server["exit_code"] != 0:
            found.append(f"server{number}: exit {server['exit_code']}")
        if server["maintenance_errors"] or any(s["worker_errors"] for s in server["economy_stats"]):
            found.append(f"server{number}: maintenance errors")
    if not any(s["cgroup"]["delta_runs_seen"] for s in report["servers"]):
        found.append("no delta publish observed")
    if report["sql_store_file_created"]:
        found.append("a separate SQL store was created")
    return found


# ---------------------------------------------------------------- remote role

def remote_main(args):
    here = Path(__file__).resolve()
    repo = here.parents[2]
    archive = io.BytesIO()
    manifest = {}

    def keep(info):
        if "__pycache__" in info.name or info.name.rsplit("/", 1)[-1].startswith("."):
            return None
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        return info

    git = lambda *a: subprocess.check_output(
        ["git", "--no-optional-locks", "-C", repo, *a], text=True).rstrip("\n")
    commit = git("rev-parse", "HEAD")
    status = git("status", "--porcelain", "-uall", "--", *base.SOURCES).splitlines()
    with tarfile.open(fileobj=archive, mode="w:gz") as tar:
        for entry in base.SOURCES:
            tar.add(repo / entry, f"src-copy/{entry}", filter=keep)
        tar.add(here, "harness.py", filter=keep)
        tar.add(here.parent / "economy_documents_acceptance.py",
                "economy_documents_acceptance.py", filter=keep)
    with tarfile.open(fileobj=io.BytesIO(archive.getvalue())) as tar:
        for member in tar.getmembers():
            if member.isfile():
                manifest[member.name.removeprefix("src-copy/")] = \
                    hashlib.sha256(tar.extractfile(member).read()).hexdigest()
    changed = [line[3:].split(" -> ")[-1] for line in status]
    provenance = {
        "git_commit": commit,
        "modified_in_source": status,
        "modified_file_sha256": {p: manifest.get(p, "not packaged") for p in changed},
        "harness_sha256": manifest["harness.py"],
        "harness_base_sha256": manifest["economy_documents_acceptance.py"],
        "source_tree_sha256": hashlib.sha256("".join(
            f"{v}  {k}\n" for k, v in sorted(manifest.items())).encode()).hexdigest(),
    }
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    (out / "source.sha256").write_text(
        "".join(f"{v}  {k}\n" for k, v in sorted(manifest.items())))

    def ssh(command, **kw):
        return subprocess.run(["ssh", "-o", "BatchMode=yes", args.ssh, command],
                              check=True, capture_output=True, **kw).stdout

    lab = ssh("umask 077; mktemp -d /var/tmp/emda-sqlaccept.XXXXXXXX", timeout=30).decode().strip()
    if not re.fullmatch(r"/var/tmp/emda-sqlaccept\.[A-Za-z0-9]{8}", lab):
        raise SystemExit("unexpected lab directory")
    try:
        ssh(f"tar -xzf - -C {lab} --no-same-owner", input=archive.getvalue(), timeout=120)
        output = ssh(f"timeout -s INT 1200 python3 -B {lab}/harness.py host --lab {lab} "
                     f"--records {args.records} --rounds {args.rounds}", timeout=1230).decode()
        line = [l for l in output.splitlines() if l.startswith("REPORT ")][-1]
        report = {**provenance, **json.loads(line[7:])}
    finally:
        name = lab.rsplit("/", 1)[1].replace(".", "-")
        left = ssh(f"docker ps -aq --filter name=^{name}- | xargs -r docker rm -f >/dev/null; "
                   f"rm -rf -- {lab}; docker ps -aq --filter name=^{name}- | wc -l; "
                   f"test -e {lab} && echo present || echo removed", timeout=90).decode().split()
        print("cleanup: containers_left=%s lab=%s" % tuple(left))
    report["cleanup"] = {"containers_left": int(left[0]), "lab": left[1]}
    report["working_tree_changed_during_run"] = sorted(
        path for path, digest in manifest.items()
        if path.startswith(("src/", "sdk/python/", "tests/", "examples/", "Cargo."))
        and (not (repo / path).is_file()
             or hashlib.sha256((repo / path).read_bytes()).hexdigest() != digest))
    (out / "report.json").write_text(json.dumps(report, indent=1) + "\n")
    print(json.dumps({k: report.get(k) for k in ("status", "failures", "harness_error")}))
    if report["status"] != "pass":
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("role", choices=("remote", "host", "client"))
    parser.add_argument("--ssh")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--lab", type=Path)
    parser.add_argument("--sdk", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--phase")
    parser.add_argument("--records", type=int, default=12000)
    parser.add_argument("--rounds", type=int, default=2)
    args = parser.parse_args()
    if args.role == "remote" and not (args.ssh and args.out):
        parser.error("remote needs --ssh and --out")
    # The kv-writer scope checks use r00001 and r01001.
    if args.records < 2000:
        parser.error("--records must be at least 2000")
    {"remote": remote_main, "host": host_main, "client": client_main}[args.role](args)


if __name__ == "__main__":
    main()
