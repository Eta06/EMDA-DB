"""KV prototype acceptance for economy data behind the real TLS service.

Runs on a Linux Docker host. The server binary runs alone in a container
limited to 64 MiB with swap disabled; clients connect from the host over
TLS sessions. Phases: grow (distinct keys), churn (updates and deletes of
the same keys), graceful shutdown and restart in a fresh container of the
same limit, then exact verification of every key. Records end-to-end
request latency, error classes, the economy usage report, and the
container's cgroup memory peak and OOM events.

This is a KV prototype acceptance, not an SQL or Harbor acceptance.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time

IMAGE = "debian:bookworm-slim"
SESSION_LIMIT = 8000


def docker(*args, timeout=60):
    return subprocess.check_output(["docker", *map(str, args)], text=True, timeout=timeout).strip()


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def cgroup_dir(container_id):
    return Path(f"/sys/fs/cgroup/system.slice/docker-{container_id}.scope")


def cgroup_snapshot(container_id):
    group = cgroup_dir(container_id)
    stat = dict(line.split() for line in (group / "memory.stat").read_text().splitlines())
    events = dict(line.split() for line in (group / "memory.events").read_text().splitlines())
    return {
        "max_bytes": (group / "memory.max").read_text().strip(),
        "swap_max": (group / "memory.swap.max").read_text().strip(),
        "peak_mib": int((group / "memory.peak").read_text()) / 2**20,
        "anon_mib": int(stat["anon"]) / 2**20,
        "file_mib": int(stat["file"]) / 2**20,
        "oom": int(events["oom"]),
        "oom_kill": int(events["oom_kill"]),
        "max_events": int(events["max"]),
    }


SLOW_MS = 50
# An action returning SKIP did nothing; it is not counted or timed.
SKIP = object()


class AnonSampler:
    """Samples the container's anonymous memory every 20 ms (high-water)."""

    def __init__(self, container_id):
        self.path = cgroup_dir(container_id) / "memory.stat"
        self.peak = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while not self.stop.is_set():
            try:
                for line in self.path.read_text().splitlines():
                    if line.startswith("anon "):
                        self.peak = max(self.peak, int(line.split()[1]))
                        break
            except OSError:
                return
            self.stop.wait(0.02)

    def finish(self):
        self.stop.set()
        self.thread.join()
        return round(self.peak / 2**20, 1)


def start_server(root, name, env=()):
    container = docker(
        "run", "-d", "--name", name, "--memory=64m", "--memory-swap=64m", "--cpus=2",
        "--network", "host", *[arg for item in env for arg in ("-e", item)],
        "-v", f"{root}:{root}", IMAGE, str(root / "emda-server"), str(root / "server.json"),
    )
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        for line in docker("logs", container).splitlines():
            if line.startswith("READY 127.0.0.1:"):
                return container, int(line.rsplit(":", 1)[1])
        if docker("inspect", "--format", "{{.State.Running}}", container) != "true":
            raise RuntimeError("server exited: " + docker("logs", container))
        time.sleep(0.1)
    raise TimeoutError("server ready")


def stop_server(container, kill=False):
    if kill:
        docker("kill", container)
    else:
        docker("stop", "-t", 60, container, timeout=90)
    code = docker("inspect", "--format", "{{.State.ExitCode}}", container)
    output = subprocess.run(["docker", "logs", container], capture_output=True, text=True,
                            timeout=60)
    logs = output.stdout + output.stderr
    docker("rm", container)
    stats = [json.loads(line.split(" ", 1)[1]) for line in logs.splitlines()
             if line.startswith("ECONOMY_STATS ")]
    timeline = []
    for line in logs.splitlines():
        if line.startswith("DELTA_TIMELINE "):
            fields = line.split()
            event = {"kind": fields[1]}
            for field in fields[2:]:
                key, _, val = field.partition("=")
                event[key] = int(val) if val.isdigit() else val
            timeline.append(event)
    TIMELINES.append(timeline)
    SERVER_NOTES.extend(line for line in logs.splitlines() if "reclaim" in line)
    return int(code), stats or {"no_stats_log_tail": logs.splitlines()[-5:]}


TIMELINES = []
SERVER_NOTES = []


def correlate(slow, timeline):
    """Server events overlapping each slow request (by wall-clock ms)."""
    out = []
    for request in slow:
        begin, end = request["end_unix_ms"] - request["ms"], request["end_unix_ms"]
        near = [e for e in timeline
                if e.get("end_unix_ms", 0) - e.get("ms", 0) <= end + 5
                and e.get("end_unix_ms", 0) >= begin - 5]
        out.append({**request, "server_events": near[:6]})
    return out


def value(i, round_):
    return (i.to_bytes(8, "big") + round_.to_bytes(8, "big")) * 4


def deleted(i, round_):
    return (i * 7 + round_) % 5 == 0


# Per-key acknowledgement model. A write applies to the model only when the
# server acknowledged it; a definite refusal leaves the model unchanged; any
# other failure (outcome unknown, timeout, transport) makes both the old and
# the attempted value acceptable for that key, reported separately.
ABSENT = object()
MODEL = {}
UNKNOWN = {}
DEFINITE = {"limit", "busy", "rate_limited", "unavailable", "invalid_request",
            "invalid_operation", "forbidden", "unauthorized", "not_found", "conflict"}
OUTCOMES = {"acknowledged": 0, "refused": 0, "unknown": 0}
OUTCOME_LOCK = threading.Lock()


def count(outcome):
    with OUTCOME_LOCK:
        OUTCOMES[outcome] += 1


def acked(op):
    """Wraps op(i) -> (expected value or None for a delete, call(session))."""
    def action(session, i):
        expected, call = op(i)
        try:
            call(session)
        except Exception as error:
            code = getattr(error, "code", None)
            if type(error).__name__ == "ServerError" and code in DEFINITE:
                count("refused")
            else:
                count("unknown")
                UNKNOWN.setdefault(i, {MODEL.get(i, None)}).add(expected)
            raise
        count("acknowledged")
        MODEL[i] = expected
        UNKNOWN.pop(i, None)
    return action


def safe(call):
    """Records a failure instead of aborting the run (and leaking containers)."""
    try:
        return call()
    except Exception as error:  # recorded, never retried
        return {"error": type(error).__name__ + ":" + str(getattr(error, "code", ""))}


def percentile(samples, q):
    ordered = sorted(samples)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))] / 1e6 if ordered else None


def drive(make_client, worker, keys_per_client, action):
    began = time.monotonic()
    latencies, errors, slow, failed = [], {}, [], []
    client = make_client()
    session, used = None, 0
    try:
        for i in range(worker * keys_per_client, (worker + 1) * keys_per_client):
            if session is None or used >= SESSION_LIMIT:
                if session is not None:
                    session.close()
                session, used = client.open_session(), 0
            start = time.perf_counter_ns()
            try:
                if action(session, i) is SKIP:
                    continue
            except Exception as error:  # recorded, never retried
                name = type(error).__name__ + ":" + str(getattr(error, "code", ""))
                errors[name] = errors.get(name, 0) + 1
                failed.append(i)
                session.close()
                session = None
            elapsed = time.perf_counter_ns() - start
            latencies.append(elapsed)
            if elapsed >= SLOW_MS * 1_000_000:
                slow.append({"end_unix_ms": time.time_ns() // 1_000_000,
                             "ms": round(elapsed / 1e6, 1)})
            used += 1
    finally:
        if session is not None:
            session.close()
    return latencies, errors, slow, time.monotonic() - began, failed


def phase(make_client, clients, keys_per_client, action, container, failed_out=None):
    sampler = AnonSampler(container)
    begin = time.monotonic()
    with ThreadPoolExecutor(clients) as pool:
        results = list(pool.map(lambda w: drive(make_client, w, keys_per_client, action),
                                range(clients)))
    seconds = time.monotonic() - begin
    anon_peak = sampler.finish()
    latencies = [sample for result in results for sample in result[0]]
    slow = sorted((s for result in results for s in result[2]), key=lambda s: -s["ms"])
    errors = {}
    # Fairness across clients: each issues the same number of requests, so
    # a starved client finishes late and has a worse tail.
    finish = sorted(result[3] for result in results)
    client_p99 = sorted(percentile(result[0], .99) for result in results)
    fairness = {
        "client_seconds_min_med_max": [round(finish[0], 2), round(finish[len(finish) // 2], 2),
                                       round(finish[-1], 2)],
        "client_p99_ms_min_med_max": [round(client_p99[0], 1),
                                      round(client_p99[len(client_p99) // 2], 1),
                                      round(client_p99[-1], 1)],
        "p999_ms": percentile(latencies, .999),
    }
    if failed_out is not None:
        for result in results:
            failed_out.update(result[4])
    for _, result_errors, _, _, _ in results:
        for name, count in result_errors.items():
            errors[name] = errors.get(name, 0) + count
    return {
        "seconds": round(seconds, 2),
        "ops_per_s": round(len(latencies) / seconds),
        "p50_ms": percentile(latencies, .5),
        "p99_ms": percentile(latencies, .99),
        "max_ms": percentile(latencies, 1.0),
        "errors": errors,
        "anon_peak_mib": anon_peak,
        "fairness": fairness,
        "slow_requests": len(slow),
        "slowest": slow[:10],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--sdk", required=True, type=Path)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--clients", type=int, default=8)
    parser.add_argument("--keys", type=int, default=200_000)
    parser.add_argument("--quota", type=int, default=512 << 20)
    parser.add_argument("--group-commit", action="store_true")
    parser.add_argument("--reclaim-grant", type=int, default=None,
                        help="after churn, reclaim economy data with this grant (bytes)")
    parser.add_argument("--reclaim-reserve", action="store_true",
                        help="keep room for the next reclaim in the quota")
    parser.add_argument("--server-env", action="append", default=[],
                        help="KEY=VALUE passed to the server container")
    args = parser.parse_args()
    sys.path.insert(0, str(args.sdk))
    from emda_db import Client

    root = private_dir(args.root)
    assert not any(root.iterdir()), "fixture root must be new and empty"
    (root / "emda-server").write_bytes(args.binary.read_bytes())
    os.chmod(root / "emda-server", 0o700)
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
                    "-keyout", root / "key.pem", "-out", root / "cert.pem"],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    private_dir(root / "projects")
    project = private_dir(root / "projects" / "bench")
    private_dir(project / "data")
    private_dir(project / "sql")
    docker("run", "--rm", "-v", f"{root}:{root}", IMAGE, str(root / "emda-server"),
           "prepare-economy-data", str(project / "data"))
    token = secrets.token_hex(32)
    clients = args.clients
    keys_per_client = args.keys // clients
    (root / "server.json").write_text(json.dumps({
        "bind": "127.0.0.1:0", "data_root": str(root / "projects"),
        "tls_cert": str(root / "cert.pem"), "tls_key": str(root / "key.pem"),
        "max_connections": min(128, clients * 2 + 8), "timeout_ms": 15000,
        "projects": [{"id": "bench", "max_in_flight": clients + 4, "data_log_bytes": 8 << 20,
                      "sql_log_bytes": 1 << 20, "max_live_keys_per_store": 16384,
                      "economy_data_bytes": args.quota,
                      "economy_group_commit": args.group_commit,
                      **({"economy_reclaim_max_grant_bytes": max(args.reclaim_grant, 1)}
                         if args.reclaim_grant is not None else {}),
                      **({"economy_reclaim_reserve": True} if args.reclaim_reserve else {}),
                      "credentials": [{"id": "owner", "role": "admin",
                                       "expires_unix_seconds": 4102444800,
                                       "token_sha256": hashlib.sha256(bytes.fromhex(token)).hexdigest()}]}],
    }))
    report = {"label": "economy KV prototype acceptance (not SQL/Harbor)",
              "clients": clients, "group_commit": args.group_commit,
              "server_env": args.server_env, "keys": keys_per_client * clients, "quota": args.quota,
              "binary_sha256": hashlib.sha256(args.binary.read_bytes()).hexdigest()}

    container, port = start_server(root, "emda-economy-tls-" + secrets.token_hex(4), args.server_env)

    def make_client():
        return Client(host="127.0.0.1", port=port, server_name="localhost", project="bench",
                      credential="owner", token=token, ca_file=str(root / "cert.pem"), timeout=15)

    failed = set()

    def grow_op(i):
        return value(i, 0), lambda s: s.kv_put(f"{i:010x}", value(i, 0))

    def churn_op(i):
        if deleted(i, 1):
            return None, lambda s: s.kv_delete(f"{i:010x}")
        return value(i, 1), lambda s: s.kv_put(f"{i:010x}", value(i, 1))

    report["grow"] = phase(make_client, clients, keys_per_client, acked(grow_op), container,
                           failed)
    churn = acked(churn_op)
    report["churn"] = phase(make_client, clients, keys_per_client, churn, container, failed)
    report["refused_keys_before_reclaim"] = len(failed)
    # Not part of the timed phases: SQL is refused for economy data.
    try:
        make_client().sql("SELECT 1")
        report["sql_refused"] = False
    except Exception as error:
        report["sql_refused"] = type(error).__name__ + ":" + str(getattr(error, "code", ""))
    report["usage"] = make_client().project_usage().get("economy_data")
    if args.reclaim_grant is not None:
        project_dir = root / "projects" / "bench"
        stop_sampling = threading.Event()
        peak = {"bytes": 0, "entries": set()}

        def sample():
            # Everything reclaim can write next to the store: the store, the
            # sibling, its own stage, the marker and any other stage.
            while not stop_sampling.is_set():
                total = 0
                for entry in project_dir.iterdir():
                    if entry.name == "sql":
                        continue
                    try:
                        total += sum(p.stat().st_size for p in entry.rglob("*") if p.is_file()) \
                            if entry.is_dir() else entry.stat().st_size
                        peak["entries"].add(entry.name)
                    except OSError:
                        pass
                peak["bytes"] = max(peak["bytes"], total)
                stop_sampling.wait(0.005)

        sampler = threading.Thread(target=sample, daemon=True)
        sampler.start()
        began = time.monotonic()
        try:
            result = make_client().request({"op": "economy_reclaim",
                                             "grant_bytes": args.reclaim_grant})
        except Exception as error:  # recorded, never retried
            result = {"error": type(error).__name__ + ":" + str(getattr(error, "code", ""))}
        stop_sampling.set()
        sampler.join()
        report["reclaim"] = {
            "seconds": round(time.monotonic() - began, 2),
            "result": result,
            "disk_peak_bytes": peak["bytes"],
            "entries_seen": sorted(peak["entries"]),
            "usage_after": safe(lambda: make_client().project_usage().get("economy_data")),
            "cgroup_after": cgroup_snapshot(container),
        }
        # Every key whose write was refused is written again (its final
        # churn operation); the reclaim must have made room for all.
        refused = sorted(failed)
        if refused:
            failed_again = set()
            per = max(1, -(-len(refused) // clients))
            chunks = [refused[k:k + per] for k in range(0, len(refused), per)]

            def rewrite(s, j):
                churn(s, refused_flat[j])

            refused_flat = [i for chunk in chunks for i in chunk]
            report["rewrite"] = phase(make_client, 1, len(refused_flat), rewrite, container,
                                      failed_again)
            report["rewrite"]["refused_again"] = len(failed_again)
    report["cgroup_before_stop"] = cgroup_snapshot(container)
    report["stop_exit"], report["stats_before_stop"] = stop_server(container)
    for name in ("grow", "churn"):
        report[name]["slowest"] = correlate(report[name]["slowest"], TIMELINES[-1])
    report["timeline_events"] = len(TIMELINES[-1])

    container, port = start_server(root, "emda-economy-tls-" + secrets.token_hex(4), args.server_env)
    mismatches, unknown_seen = [], []

    def verify(s, i):
        actual = s.kv_get(f"{i:010x}")
        if i in UNKNOWN:
            unknown_seen.append(i)
            if actual not in UNKNOWN[i]:
                mismatches.append(i)
        elif actual != MODEL.get(i):
            mismatches.append(i)

    report["verify"] = phase(make_client, clients, keys_per_client, verify, container)
    # Against the acknowledged model: refused writes were never applied.
    report["verify"]["mismatches"] = len(mismatches)
    report["verify"]["unknown_keys"] = len(unknown_seen)
    report["write_outcomes"] = dict(OUTCOMES)
    # How many keys differ from the workload's intended final state only
    # because their writes were refused (expected, not data loss).
    report["verify"]["not_intended_final"] = sum(
        1 for i in range(keys_per_client * clients)
        if MODEL.get(i) != (None if deleted(i, 1) else value(i, 1)))
    report["cgroup_after_verify"] = cgroup_snapshot(container)
    report["stop_exit_after_verify"], report["stats_after_verify"] = stop_server(container)
    report["server_reclaim_notes"] = SERVER_NOTES
    print(json.dumps(report, indent=1))
    if mismatches or report["verify"]["errors"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
