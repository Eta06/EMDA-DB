"""Measure Harbor SQL policy on macOS using two ingress builds and one fixed worker."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "sdk/python")]
from benchmarks.macos_process_resources import ProcessResources
from emda_db import Client, ServerError
from sdk_upgrade_matrix import launch_ingress_process, start_routes
from test_conditional_kv import _PROFILES, _ServerFixture, _TOKENS


def cells():
    point = "SELECT id FROM items WHERE id = ?"
    wide = "SELECT id FROM items WHERE " + " OR ".join(f"id = {i}" for i in range(1, 13))
    return [
        ("control", "reader", point, [1], [[1]]),
        ("filtered", "scoped-reader", point, [1], [[1]]),
        ("long", "scoped-reader", wide, [], [[1]]),
        ("denied", "scoped-reader", "SELECT id FROM private_items", [], None),
    ]


def measure(session, cell, count, meter, processes, connections, expect_route):
    name, _, sql, params, rows = cell
    expected = None if rows is None else {"columns": ["id"], "rows": rows}

    def call():
        start = time.perf_counter_ns()
        try:
            reply = session.sql_read(sql, params)
        except ServerError as exc:
            elapsed = time.perf_counter_ns() - start
            if expected is not None or exc.code != "forbidden":
                raise
        else:
            elapsed = time.perf_counter_ns() - start
            if expected is None or reply != expected:
                raise RuntimeError(f"{name} response mismatch")
        return elapsed

    def cpu(proc):
        usage = meter.snapshot(proc.pid)
        return usage["user_ns"] + usage["system_ns"]

    for _ in range(12):
        call()
    before = list(map(cpu, processes))
    initial = len(connections)
    samples = [call() for _ in range(count)]
    routed = len(connections) - initial
    after = list(map(cpu, processes))
    if routed != (count if expect_route else 0):
        raise RuntimeError(f"{name} unexpected worker connections: {routed}")
    samples.sort()
    ingress, worker = [(b - a) / count for a, b in zip(before, after)]
    return dict(cell=name, calls=count, connections=routed,
                mean_ns=statistics.mean(samples), p50_ns=samples[(count - 1) // 2],
                p99_ns=samples[(99 * count - 1) // 100],
                ingress_cpu_ns=ingress, worker_cpu_ns=worker)


def run(args):
    meter = ProcessResources()
    os.environ["EMDA_SERVER"] = str(args.worker)
    fx = _ServerFixture()
    settings = json.loads(fx.config_path.read_text())
    projects = settings["projects"]
    for project in projects:
        if project["id"] == "economy":
            project["economy_sql"] = True
        for cred in project["credentials"]:
            if cred["id"] == "scoped-reader":
                cred["scope"].update(sql_tables={"items": "read"},
                                     sql_row_filters={"items": {"column": "tenant", "equals": "a"}})
    fx.config_path.write_text(json.dumps(settings))
    trials = []
    with fx, ExitStack() as stack:
        for profile in _PROFILES:
            admin = fx.client(profile, "admin")
            admin.sql("CREATE TABLE items (id INTEGER PRIMARY KEY, tenant TEXT)")
            admin.sql("INSERT INTO items VALUES (1, 'a'), (2, 'b')")
            admin.sql("CREATE TABLE private_items (id INTEGER PRIMARY KEY)")
            admin.sql("INSERT INTO private_items VALUES (3)")
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp")))
        connections = []
        routes = start_routes(stack, root, fx.port, fx.cert, projects,
                              on_connect=lambda: connections.append(1))
        for i, arm in enumerate("abbabaabbaababba"[:args.trials]):
            with ExitStack() as scope:
                binary = args.baseline if arm == "a" else args.candidate
                ingress, port = launch_ingress_process(scope, binary, root, fx.cert,
                                                       projects, routes, tls_key=fx.key)
                for profile in _PROFILES[::1 if i % 2 == 0 else -1]:
                    for cell in cells():
                        name, credential = cell[:2]
                        print(i, arm, profile, name, file=sys.stderr)
                        client = Client(host="127.0.0.1", port=port, server_name="localhost",
                                        project=profile, credential=credential,
                                        token=_TOKENS[profile, credential], ca_file=fx.cert)
                        with client.open_session() as session:
                            row = measure(session, cell, args.calls, meter, [ingress, fx.process],
                                          connections, arm == "a" or name != "denied")
                        trials.append(dict(trial=i, arm=arm, profile=profile, **row))
    return trials


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    names = ("baseline", "candidate", "worker")
    for name in names:
        parser.add_argument(name, type=Path)
    parser.add_argument("--calls", type=int, default=200)
    parser.add_argument("--trials", type=int, choices=(4, 8, 16), default=16)
    args = parser.parse_args()
    if not 1 <= args.calls <= 4000:
        parser.error("--calls must be in 1..4000")
    hashes = {k: hashlib.sha256(getattr(args, k).read_bytes()).hexdigest() for k in names}
    if hashes["baseline"] == hashes["candidate"]:
        parser.error("expected distinct ingress binaries")
    print(json.dumps(dict(sha256=hashes, trials=run(args)), indent=2))
