"""Cost of the reclaim reserve's lookup candidate, isolated (diagnostic).

Same binary and workload in two arms that differ only in
EMDA_PROBE_RESERVE_LOOKUP (the fold bound candidate is on in both). The
quota is large enough that neither arm refuses a write, so both arms
complete the same number of successful requests. Each run starts a new
server process on a new fixture and measures, in order:

  new_keys        distinct new keys (put)
  wide_first      random overwrites/deletes across all keys, first pass
  wide_warmed     the same kind of pass after an explicit read pass over
                  exactly those keys (warming caches; no global flush)
  hot_first       overwrites/deletes of 1,000 hot keys, first pass
  hot_warmed      the same again

For each phase: throughput, latency percentiles, the container cgroup's
block I/O counters (io.stat read/write bytes and operations) and the
anonymous-memory high-water mark. After a graceful stop and restart every
key is verified against the per-key acknowledgement model.

Nothing here proves cold or warm cache state beyond the I/O counters.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import secrets
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import economy_tls_acceptance as base  # noqa: E402


def io_counters(container):
    totals = {"rbytes": 0, "wbytes": 0, "rios": 0, "wios": 0}
    path = base.cgroup_dir(container) / "io.stat"
    for line in path.read_text().splitlines():
        for field in line.split()[1:]:
            key, _, value = field.partition("=")
            if key in totals:
                totals[key] += int(value)
    return totals


def partition(ops, clients):
    """Each key's operations go to one client, in order, so the model is exact."""
    parts = [[] for _ in range(clients)]
    for index, op in ops:
        parts[index % clients].append((index, op))
    return parts


def diagnostics(make_client):
    usage = base.safe(lambda: make_client().project_usage().get("economy_data"))
    return (usage or {}).get("diagnostics") or {}


def measured(make_client, clients, ops, container):
    """Runs `ops` (a list of (key index, op)) across clients, per key in order."""
    parts = partition(ops, clients)
    per = max(len(part) for part in parts)
    diag_before = diagnostics(make_client)
    before = io_counters(container)

    def action(session, j):
        worker, offset = divmod(j, per)
        if offset >= len(parts[worker]):
            return base.SKIP
        index, op = parts[worker][offset]
        return op(session, index)

    result = base.phase(make_client, clients, per, action, container)
    after = io_counters(container)
    diag_after = diagnostics(make_client)
    result["io"] = {key: after[key] - before[key] for key in before}
    # Index block cache lookups and the maintenance worker's own thread I/O
    # during the phase; request-path physical reads are roughly
    # io.rbytes - worker_read_bytes.
    result["diagnostics"] = {key: diag_after.get(key, 0) - diag_before.get(key, 0)
                             for key in diag_after if isinstance(diag_after.get(key), int)
                             and not key.endswith("limit_bytes") and key != "index_cache_bytes"}
    result["index_cache_bytes"] = diag_after.get("index_cache_bytes")
    result["requests"] = len(ops)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--sdk", required=True, type=Path)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--clients", type=int, default=16)
    parser.add_argument("--keys", type=int, default=100_000)
    parser.add_argument("--wide", type=int, default=50_000)
    parser.add_argument("--hot-ops", type=int, default=20_000)
    parser.add_argument("--lookup", action="store_true")
    parser.add_argument("--quota", type=int, default=512 << 20)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--phases", default="new_keys,wide_first,warm_reads,wide_warmed,"
                        "hot_first,hot_warmed")
    args = parser.parse_args()
    sys.path.insert(0, str(args.sdk))
    from emda_db import Client

    root = base.private_dir(args.root)
    assert not any(root.iterdir()), "fixture root must be new and empty"
    (root / "emda-server").write_bytes(args.binary.read_bytes())
    os.chmod(root / "emda-server", 0o700)
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
                    "-keyout", root / "key.pem", "-out", root / "cert.pem"],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base.private_dir(root / "projects")
    project = base.private_dir(root / "projects" / "bench")
    base.private_dir(project / "data")
    base.private_dir(project / "sql")
    base.docker("run", "--rm", "-v", f"{root}:{root}", base.IMAGE, str(root / "emda-server"),
                "prepare-economy-data", str(project / "data"))
    token = secrets.token_hex(32)
    clients = args.clients
    (root / "server.json").write_text(json.dumps({
        "bind": "127.0.0.1:0", "data_root": str(root / "projects"),
        "tls_cert": str(root / "cert.pem"), "tls_key": str(root / "key.pem"),
        "max_connections": min(128, clients * 2 + 8), "timeout_ms": 15000,
        "projects": [{"id": "bench", "max_in_flight": clients + 4, "data_log_bytes": 8 << 20,
                      "sql_log_bytes": 1 << 20, "max_live_keys_per_store": 16384,
                      "economy_data_bytes": args.quota, "economy_group_commit": True,
                      "economy_reclaim_max_grant_bytes": 1, "economy_reclaim_reserve": True,
                      "credentials": [{"id": "owner", "role": "admin",
                                       "expires_unix_seconds": 4102444800,
                                       "token_sha256": hashlib.sha256(bytes.fromhex(token)).hexdigest()}]}],
    }))
    env = ["EMDA_PROBE_RESERVE_FOLD_BOUND=1",
           f"EMDA_PROBE_RESERVE_LOOKUP={1 if args.lookup else 0}"]
    report = {"label": "reserve lookup cost (diagnostic, not acceptance)",
              "lookup": args.lookup, "clients": clients, "keys": args.keys,
              "wide": args.wide, "hot_ops": args.hot_ops, "quota": args.quota,
              "binary_sha256": hashlib.sha256(args.binary.read_bytes()).hexdigest()}
    container, port = base.start_server(root, "emda-economy-tls-" + secrets.token_hex(4), env)

    def make_client():
        return Client(host="127.0.0.1", port=port, server_name="localhost", project="bench",
                      credential="owner", token=token, ca_file=str(root / "cert.pem"), timeout=15)

    rng = random.Random(args.seed)

    def put(round_):
        return lambda i: (base.value(i, round_),
                          lambda s: s.kv_put(f"{i:010x}", base.value(i, round_)))

    def write(round_):
        # One in five deletes, the rest overwrite.
        def op(i):
            if rng_ops.get((i, round_)):
                return None, lambda s: s.kv_delete(f"{i:010x}")
            return base.value(i, round_), lambda s: s.kv_put(f"{i:010x}", base.value(i, round_))
        return op

    def ops_for(indices, maker):
        wrapped = base.acked(maker)
        return [(i, wrapped) for i in indices]

    def reads_for(indices):
        return [(i, lambda s, i: s.kv_get(f"{i:010x}") and None) for i in indices]

    rng_ops = {}
    keys = list(range(args.keys))
    phases = set(args.phases.split(","))

    def run(name, ops):
        if name in phases:
            report[name] = measured(make_client, clients, ops, container)

    run("new_keys", ops_for(keys, put(0)))
    wide_a = rng.sample(keys, args.wide)
    wide_b = rng.sample(keys, args.wide)
    hot = rng.sample(keys, 1000)
    hot_a = [rng.choice(hot) for _ in range(args.hot_ops)]
    hot_b = [rng.choice(hot) for _ in range(args.hot_ops)]
    for i in wide_a:
        rng_ops[(i, 1)] = rng.random() < 0.2
    for i in wide_b:
        rng_ops[(i, 2)] = rng.random() < 0.2
    for i in set(hot_a):
        rng_ops[(i, 3)] = rng.random() < 0.2
    for i in set(hot_b):
        rng_ops[(i, 4)] = rng.random() < 0.2
    run("wide_first", ops_for(wide_a, write(1)))
    run("warm_reads", reads_for(wide_b))
    run("wide_warmed", ops_for(wide_b, write(2)))
    # Each hot key is written by one client only (see partition).
    run("hot_first", ops_for(hot_a, write(3)))
    run("hot_warmed", ops_for(hot_b, write(4)))
    report["write_outcomes"] = dict(base.OUTCOMES)
    report["usage"] = base.safe(lambda: make_client().project_usage().get("economy_data"))
    report["cgroup_before_stop"] = base.cgroup_snapshot(container)
    report["stop_exit"], report["stats_before_stop"] = base.stop_server(container)

    container, port = base.start_server(root, "emda-economy-tls-" + secrets.token_hex(4), env)
    mismatches, unknown = [], []

    def verify(s, i):
        actual = s.kv_get(f"{i:010x}")
        if i in base.UNKNOWN:
            unknown.append(i)
            if actual not in base.UNKNOWN[i]:
                mismatches.append(i)
        elif actual != base.MODEL.get(i):
            mismatches.append(i)

    per = -(-args.keys // clients)
    report["verify"] = base.phase(
        make_client, clients, per,
        lambda s, i: verify(s, i) if i < args.keys else base.SKIP, container)
    report["verify"]["mismatches"] = len(mismatches)
    report["verify"]["unknown_keys"] = len(unknown)
    report["stop_exit_after_verify"], _ = base.stop_server(container)
    for name in ("new_keys", "wide_first", "warm_reads", "wide_warmed", "hot_first",
                 "hot_warmed", "verify"):
        if name in report:
            report[name].pop("slowest", None)
    print(json.dumps(report, indent=1))
    refused = report["write_outcomes"]["refused"] + report["write_outcomes"]["unknown"]
    if mismatches or refused:
        sys.exit(1)


if __name__ == "__main__":
    main()
