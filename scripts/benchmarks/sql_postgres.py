"""Runs the SQL workloads of examples/sql_bench.rs and sql_join_bench.rs on
PostgreSQL through pgbench, for comparison with EMDA and SQLite.

usage: python3 -m scripts.benchmarks.sql_postgres <pg_bin_dir> <work_dir> <out.jsonl>
Use --client-bin and --backend to compare another compatible server with
the same PostgreSQL client tools.

A private cluster is created in <work_dir> and reached only through a Unix
socket there. Durability matches the embedded engines: fsync=on,
synchronous_commit=on, full_page_writes=on and, on macOS,
wal_sync_method=fsync_writethrough so commits flush the drive cache as
F_FULLFSYNC does. Every transaction runs SERIALIZABLE, as EMDA's do. Each
workload is one pgbench script with prepared statements and one client;
the p50 is taken from pgbench's per-transaction latency log. Tables,
indexes and rows match the Rust harnesses (10,000 rows; 2,000 users).
"""
import argparse
from contextlib import contextmanager
import json
import os
import pathlib
import statistics
import subprocess
import sys
import tempfile
import time

ROWS = 10_000
USERS = 2_000
OPS = 100
SCAN_OPS = 20

SETUP = f"""
CREATE TABLE items (id integer PRIMARY KEY, name text NOT NULL, score double precision, active boolean);
INSERT INTO items SELECT g, 'name-' || lpad(g::text, 8, '0'), g / 4.0, g % 3 = 0 FROM generate_series(0, {ROWS - 1}) g;
CREATE TABLE items1 (id integer PRIMARY KEY, code integer NOT NULL, tag text NOT NULL, active boolean NOT NULL, score double precision);
CREATE INDEX idx1_code ON items1 (code);
INSERT INTO items1 SELECT g, g * 3 + 7, 'tag-' || lpad((g % 200)::text, 4, '0'), g % 2 = 0, g / 4.0 FROM generate_series(0, {ROWS - 1}) g;
CREATE TABLE items3 (id integer PRIMARY KEY, code integer NOT NULL, tag text NOT NULL, active boolean NOT NULL, score double precision);
CREATE INDEX idx3_code ON items3 (code);
CREATE INDEX idx3_tag ON items3 (tag);
CREATE INDEX idx3_active ON items3 (active);
INSERT INTO items3 SELECT * FROM items1;
CREATE TABLE agg_items (id integer PRIMARY KEY, grp integer NOT NULL, val integer NOT NULL, score double precision, active boolean NOT NULL);
INSERT INTO agg_items SELECT g, g % 100, g * 3 + 1, g / 4.0, g % 3 = 0 FROM generate_series(0, {ROWS - 1}) g;
CREATE TABLE tx_items (id integer PRIMARY KEY, name text NOT NULL, score double precision, active boolean);
INSERT INTO tx_items SELECT * FROM items;
CREATE TABLE teams (id integer PRIMARY KEY, title text NOT NULL);
CREATE TABLE users (id integer PRIMARY KEY, name text NOT NULL, team integer);
CREATE TABLE orders (id integer PRIMARY KEY, user_id integer, total double precision);
CREATE INDEX orders_user ON orders (user_id);
CREATE INDEX users_team ON users (team);
INSERT INTO teams SELECT g, 'team-' || g FROM generate_series(0, 49) g;
INSERT INTO users SELECT g, 'user-' || lpad(((g * 7919) % {USERS})::text, 8, '0'), g % 50 FROM generate_series(0, {USERS - 1}) g;
INSERT INTO orders SELECT g, g / 2, (g % 97) / 4.0 FROM generate_series(0, {USERS * 2 - 1}) g;
"""

NEXT = "\\set i :i + 1\n"
POINT_ID = NEXT + f"\\set id (:i * 7919) % {ROWS}\n"
JOIN_ID = NEXT + f"\\set id (:i * 7919) % {USERS}\n"

# name -> (pgbench script, transactions). Each script is one measured
# transaction; statements without BEGIN autocommit.
WORKLOADS = {
    # Protocol and socket round trip with no table access: the share of every
    # other PostgreSQL latency that the in-process engines do not pay.
    "roundtrip": ("SELECT 1;\n", OPS),
    "pk_select": (POINT_ID + "SELECT id, name, score, active FROM items WHERE id = :id;\n", OPS),
    "insert": (NEXT + f"\\set id {ROWS} + :i\n" +
               "INSERT INTO items VALUES (:id, 'name-' || lpad(:id::text, 8, '0'), :id / 4.0, :id % 3 = 0);\n", OPS),
    "pk_update": (POINT_ID + "UPDATE items SET score = -1.0 WHERE id = :id;\n", OPS),
    "pk_delete": (NEXT + f"\\set id {ROWS} + :i\nDELETE FROM items WHERE id = :id;\n", OPS),
    "full_select": ("SELECT id FROM items WHERE score >= 0.0 AND active = TRUE;\n", SCAN_OPS),
    "tx_10_updates": (NEXT + "BEGIN;\n" + "".join(
        f"\\set id (:i * 7919 + {step} * 101) % {ROWS}\n"
        f"\\set score :i * 10 + {step}\nUPDATE tx_items SET score = :score WHERE id = :id;\n"
        for step in range(10)
    ) + "COMMIT;\n", OPS),
    "idx_eq": (POINT_ID + "SELECT id, code, tag, active, score FROM items1 WHERE code = :id * 3 + 7;\n", OPS),
    "idx_range_10": (NEXT + f"\\set id (:i * 1049) % {ROWS - 10}\n"
                     "SELECT id, code, tag, active, score FROM items1 WHERE code >= :id * 3 + 7 AND code < :id * 3 + 37;\n", OPS),
    "insert_1idx": ("\\set id random(20000, 600000000)\nINSERT INTO items1 VALUES (:id, :id * 3 + 7, 'tag-0001', true, 1.5);\n", OPS),
    "insert_3idx": ("\\set id random(20000, 600000000)\nINSERT INTO items3 VALUES (:id, :id * 3 + 7, 'tag-0001', true, 1.5);\n", OPS),
    "count_star": ("SELECT COUNT(*) FROM agg_items;\n", SCAN_OPS),
    "sum_where": ("SELECT SUM(val) FROM agg_items WHERE active = TRUE AND score >= 0.0;\n", SCAN_OPS),
    "group_by_100": ("SELECT grp, COUNT(*), SUM(val), AVG(score) FROM agg_items GROUP BY grp;\n", SCAN_OPS),
    "point": (JOIN_ID + "SELECT u.name, t.title FROM users u JOIN teams t ON t.id = u.team WHERE u.id = :id;\n", OPS),
    "fanout": (JOIN_ID + "SELECT u.name, o.total FROM users u JOIN orders o ON o.user_id = u.id WHERE u.id = :id;\n", OPS),
    "team_scan": (NEXT + "\\set t :i % 50\nSELECT u.name, t.title FROM users u JOIN teams t ON t.id = u.team WHERE u.team = :t ORDER BY u.name;\n", SCAN_OPS),
    "three_way": ("SELECT o.id, u.name, t.title FROM orders o JOIN users u ON u.id = o.user_id JOIN teams t ON t.id = u.team WHERE o.total > 20.0 ORDER BY o.id LIMIT 20;\n", SCAN_OPS),
}

CONF = """
listen_addresses = ''
unix_socket_directories = '{sock}'
port = 55433
fsync = on
synchronous_commit = on
full_page_writes = on
wal_sync_method = {sync}
default_transaction_isolation = 'serializable'
max_connections = 10
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server_bin", type=pathlib.Path)
    parser.add_argument("work", type=pathlib.Path)
    parser.add_argument("out", type=pathlib.Path)
    parser.add_argument("--client-bin", type=pathlib.Path)
    parser.add_argument("--backend", choices=["postgresql", "pgrust"], default="postgresql")
    args = parser.parse_args()
    pg = args.server_bin.resolve(strict=True)
    client = (args.client_bin or pg).resolve(strict=True)
    work = args.work.resolve()
    with server_cluster(pg, client, work, args.backend) as (conn, _):
        result = measure(client, conn, work, args.backend)
        with args.out.open("a") as output:
            output.write(json.dumps(result) + "\n")


@contextmanager
def server_cluster(pg, client, work, backend, *, initialize=True):
    data = work / "data"
    work.mkdir(parents=True, exist_ok=True)
    # Unix socket paths are limited to about 100 bytes, so the socket lives
    # in a short private directory (mode 0700) rather than under <work_dir>.
    run = lambda *cmd, **kw: subprocess.run(cmd, check=True, **kw)
    env = os.environ.copy()
    if backend == "pgrust":
        env["RUST_MIN_STACK"] = "33554432"
    if initialize:
        run(pg / "initdb", "-D", data, "-A", "trust", "-U", "bench", "--no-sync",
            "--no-locale", "--encoding=UTF8", env=env, stdout=subprocess.DEVNULL)
    sync = "fsync_writethrough" if sys.platform == "darwin" else "fdatasync"
    with tempfile.TemporaryDirectory(prefix="emda-pg-", dir="/tmp") as sock_dir:
        os.chmod(sock_dir, 0o700)
        io_method = subprocess.run([pg / "postgres", "-D", data, "-C", "io_method"],
                                   env=env, capture_output=True)
        with (data / "postgresql.conf").open("a") as conf:
            conf.write(CONF.format(sock=sock_dir, sync=sync))
            if io_method.returncode == 0:
                conf.write("io_method = sync\n")
        with (work / "server.log").open("w" if initialize else "a") as log:
            server = subprocess.Popen([pg / "postgres", "-D", data], env=env, stdout=log, stderr=log)
            try:
                conn = ["-h", sock_dir, "-p", "55433", "-U", "bench"]
                deadline = time.monotonic() + 15
                while subprocess.run([client / "pg_isready", *conn, "-d", "postgres", "-q"],
                                     check=False).returncode:
                    if server.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError(f"server could not start; see {work / 'server.log'}")
                    time.sleep(0.1)
                yield conn, server.pid
            finally:
                if server.poll() is None:
                    server.terminate()
                    try:
                        server.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait()


def measure(client, conn, work, backend):
    psql = [client / "psql", "-X", *conn, "-v", "ON_ERROR_STOP=1"]
    subprocess.run([client / "createdb", *conn, "bench"], check=True)
    psql += ["-d", "bench", "-At"]
    subprocess.run([*psql, "-q", "-c", SETUP], check=True)
    subprocess.run([*psql, "-q", "-c", "VACUUM ANALYZE"], check=True)
    settings = subprocess.check_output([*psql, "-c",
        "SELECT version(); SHOW fsync; SHOW synchronous_commit; SHOW full_page_writes; "
        "SHOW wal_sync_method; SHOW default_transaction_isolation; "
        "SELECT coalesce(current_setting('io_method', true), 'not exposed'); SHOW jit;"],
        text=True).strip().splitlines()
    pgbench = client / "pgbench"
    result = {"backend": backend, "settings": settings,
              "pgbench": subprocess.check_output([pgbench, "--version"], text=True).strip()}
    for name, (script, count) in WORKLOADS.items():
        path = work / f"{name}.sql"
        path.write_text(script)
        prefix = work / f"log-{name}"
        run = subprocess.run([pgbench, *conn, "-n", "-M", "prepared", "-c", "1", "-j", "1",
            "--random-seed=41", "-D", "i=-1", "-t", str(count), "-f", path, "-l", "--log-prefix", prefix, "bench"],
            check=True, capture_output=True, text=True)
        logs = list(work.glob(f"log-{name}.*"))
        lat = [int(line.split()[2]) for log in logs for line in log.read_text().splitlines()]
        if len(lat) != count:
            raise ValueError(f"{name}: expected {count} transactions, logged {len(lat)}\n{run.stdout}")
        ranked = sorted(lat)
        result[name] = {"n": len(lat), "p50_us": statistics.median(lat),
                        "p99_us": ranked[min(len(lat) - 1, round(0.99 * (len(lat) - 1)))],
                        "samples_us": lat, "pgbench_report": run.stdout}
    checks = subprocess.check_output([*psql, "-c",
        "SELECT count(*) FROM items WHERE score >= 0.0 AND active = TRUE; "
        f"SELECT count(*) FROM items WHERE id >= {ROWS}; "
        "SELECT count(*) FROM items; SELECT count(*) FROM tx_items; "
        "SELECT count(*) FROM items WHERE score = -1.0;"], text=True).split()
    result["full_select_matched"], result["leftover_inserted"], items, tx_items, updated = map(int, checks)
    expected = sum(id % 3 == 0 for id in range(ROWS)) - sum(
        (i * 7919 % ROWS) % 3 == 0 for i in range(OPS))
    if (result["leftover_inserted"] != 0 or items != ROWS or tx_items != ROWS
            or updated != OPS or result["full_select_matched"] != expected):
        raise ValueError(f"benchmark fixture row counts failed: {checks}")
    return result


if __name__ == "__main__":
    main()
