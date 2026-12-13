"""Paired TLS A/B of EMDA_PROBE_GROUP_GATHER (0 = control, 1 = gather), one binary.

Each trial: fresh private project, one closed-loop TLS session per client
process, clean stop (GATHER_STATS / ECONOMY_STATS), then a second server
reopens the project and every acknowledged operation is checked. No retries.
"""
import argparse
import hashlib
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import queue
import random
import secrets
import signal
import statistics
import subprocess
import sys
import tempfile
import time

# The digests pinned by scripts/benchmarks/kv_competitors/docker_lab.py.
PY = "python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d"
DEB = "debian@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e"


# ---- client side -----------------------------------------------------------
def plan(lane, spec):
    """Every fifth operation deletes the key written just before it."""
    for i in range(spec["ops"]):
        delete = spec["deletes"] and i % 5 == 4
        yield f"{lane:03}/{i - delete:07}", None if delete else (
            hashlib.sha256(f"{lane}/{i}".encode()).digest() * 2048)[:spec["value_bytes"]]


def connect(spec):
    sys.path.insert(0, spec["sdk"])
    from emda_db import Client
    return Client(host="127.0.0.1", port=spec["port"], server_name="localhost", project="gather",
                  credential="owner", ca_file=spec["ca"], token=os.environ["BENCH_TOKEN"],
                  timeout=15).open_session()


def lane_main(lane, spec, gate, out):
    try:
        jobs, rng, times = list(plan(lane, spec)), random.Random(lane), []
        with connect(spec) as session:
            session.kv_get("warm")
            gate.wait()
            start = time.monotonic_ns()
            for key, value in jobs:
                if spec["think_us"]:
                    time.sleep(rng.expovariate(1e6 / spec["think_us"]))
                t = time.monotonic_ns()
                session.kv_delete(key) if value is None else session.kv_put(key, value)
                times.append(time.monotonic_ns() - t)
            out.put((start, time.monotonic_ns(), times))
    except BaseException:
        gate.abort()
        raise


def client(spec):
    if spec["verify"]:
        checked = 0
        with connect(spec) as session:
            for lane in range(spec["clients"]):
                for key, value in dict(plan(lane, spec)).items():
                    if session.kv_get(key) != value:
                        raise SystemExit(f"MISMATCH after reopen: {key}")
                    checked += 1
        return dict(verified=checked)
    # Wake the project first: requests racing its opening are answered busy.
    with connect(spec) as session:
        session.kv_get("warm")
    ctx = mp.get_context("spawn")
    gate, out = ctx.Barrier(spec["clients"], timeout=60), ctx.Queue()
    procs = [ctx.Process(target=lane_main, args=(i, spec, gate, out)) for i in range(spec["clients"])]
    for p in procs:
        p.start()
    rows = []
    while len(rows) < len(procs):
        try:
            rows.append(out.get(timeout=1))
        except queue.Empty:
            if any(p.exitcode for p in procs):
                raise SystemExit("client failed")
    for p in procs:
        p.join(30)
        if p.exitcode:
            raise SystemExit("client failed")
    wall = max(r[1] for r in rows) - min(r[0] for r in rows)
    lat = sorted(t for r in rows for t in r[2])
    pick = lambda q: lat[math.ceil(q * len(lat)) - 1] / 1000
    return dict(ops=len(lat), ops_per_sec=len(lat) * 1e9 / wall, p50_us=pick(.5), p95_us=pick(.95),
                p99_us=pick(.99), max_us=lat[-1] / 1000)


# ---- host side -------------------------------------------------------------
def docker(*args, **kw):
    return subprocess.check_output(["docker", *args], text=True, **kw).strip()


def serve(opts, lab, arm, token, spec):
    """Runs one server and one client, returning the client result and stderr."""
    env = dict(os.environ, BENCH_TOKEN=token, EMDA_PROBE_GROUP_GATHER=str(arm))
    if opts.native:
        log = open(lab / "log", "w+")
        server = subprocess.Popen([opts.binary, lab / "config"], stdout=log, stderr=log, env=env)
        read = lambda: (lab / "log").read_text()
        alive = lambda: server.poll() is None
    else:
        limits = ["--cpus=2", f"--memory={opts.memory}m", f"--memory-swap={opts.memory}m"]
        cid = docker("run", "-d", "--pull=never", "--network=none", *limits, "-e", "MALLOC_ARENA_MAX=2",
                     "-e", f"EMDA_PROBE_GROUP_GATHER={arm}", "-v", f"{opts.binary}:/server:ro",
                     "-v", f"{lab}:{lab}", DEB, "/server", str(lab / "config"))
        read = lambda: docker("logs", cid, stderr=subprocess.STDOUT)
        alive = lambda: docker("inspect", "-f", "{{.State.Running}}", cid) == "true"
    try:
        until = time.monotonic() + 30
        while not (ready := [s for s in read().splitlines() if s.startswith("READY ")]):
            if time.monotonic() > until or not alive():
                raise RuntimeError("server did not start:\n" + read())
            time.sleep(.05)
        spec = dict(spec, port=int(ready[0].split()[1].rsplit(":", 1)[1]), ca=str(lab / "cert"))
        here = Path(__file__).resolve()
        if opts.native:
            command = [sys.executable, here, "client", json.dumps(dict(spec, sdk=str(opts.sdk)))]
        else:
            command = ["docker", "run", "--rm", "--pull=never", f"--network=container:{cid}", "--cpus=2",
                       "-e", "BENCH_TOKEN", "-v", f"{here}:/ab.py:ro", "-v", f"{opts.sdk}:/sdk:ro",
                       "-v", f"{lab / 'cert'}:{lab / 'cert'}:ro", PY, "python", "-B", "/ab.py", "client",
                       json.dumps(dict(spec, sdk="/sdk"))]
        result = json.loads(subprocess.check_output(command, text=True, env=env, timeout=900))
        until = time.monotonic() + 20
        while not spec["verify"] and "GATHER_STATS " not in read():
            if time.monotonic() > until:
                raise RuntimeError("project was not closed when idle:\n" + read())
            time.sleep(.1)
        if opts.native:
            server.send_signal(signal.SIGTERM)
            code = server.wait(30)
        else:
            docker("stop", "-t", "30", cid)
            code = int(docker("inspect", "-f", "{{.State.ExitCode}}", cid))
        if code:
            raise RuntimeError(f"unclean exit {code}:\n" + read())
        stats = {line.split(" ", 1)[0]: json.loads(line.split(" ", 1)[1]) for line in read().splitlines()
                 if line.startswith(("GATHER_STATS ", "ECONOMY_STATS "))}
        return result, stats
    finally:
        if opts.native:
            server.kill()
            server.wait()
            log.close()
        else:
            docker("rm", "-f", cid)


def trial(opts, profile, clients, arm):
    with tempfile.TemporaryDirectory(dir=opts.work, prefix="gather-") as folder:
        lab, token = Path(folder).resolve(), secrets.token_hex(32)
        subprocess.run(["openssl", "req", "-newkey", "rsa:2048", "-x509", "-nodes", "-days", "1", "-subj",
                        "/CN=localhost", "-addext", "subjectAltName=DNS:localhost", "-addext",
                        "basicConstraints=critical,CA:FALSE", "-keyout", lab / "key", "-out", lab / "cert"],
                       check=True, stderr=subprocess.DEVNULL)
        (lab / "projects").mkdir(mode=0o700)
        # Ordinary stores are not dropped on SIGTERM, only by the idle close.
        project = dict(id="gather", max_in_flight=32, idle_timeout_ms=3000, sql_log_bytes=1 << 20, max_live_keys_per_store=100_000,
                       data_log_bytes=128 << 20, credentials=[dict(
                           id="owner", role="admin", expires_unix_seconds=4102444800,
                           token_sha256=hashlib.sha256(bytes.fromhex(token)).hexdigest())])
        if profile == "economy":
            project["economy_data_bytes"] = 256 << 20
        (lab / "config").write_text(json.dumps(dict(
            bind="127.0.0.1:0", data_root=str(lab / "projects"), tls_cert=str(lab / "cert"),
            tls_key=str(lab / "key"), max_connections=64, max_concurrent_wakes=4, max_queued_wakes=8,
            timeout_ms=15000, projects=[project])))
        spec = dict(clients=clients, ops=max(opts.ops // clients, 1), value_bytes=opts.value_bytes,
                    deletes=opts.deletes, think_us=opts.think_us, verify=False)
        result, stats = serve(opts, lab, arm, token, spec)
        verified, _ = serve(opts, lab, arm, token, dict(spec, verify=True))
    gather = stats["GATHER_STATS"]
    syncs = stats["ECONOMY_STATS"]["group_syncs"] if profile == "economy" else gather["rounds"]
    if gather["enabled"] != bool(arm) or gather["records"] != result["ops"] or (clients == 1 and gather["waits"]):
        raise RuntimeError(f"unexpected counters: {stats}")
    return dict(profile=profile, clients=clients, arm=arm, **result, **verified, syncs=syncs, stats=stats)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--sdk", type=Path, required=True, help="directory with emda_db.py")
    parser.add_argument("--work", type=Path, required=True, help="private directory on the disk under test")
    parser.add_argument("--profiles", nargs="+", default=["economy", "ordinary"])
    parser.add_argument("--clients", type=int, nargs="+", default=[1, 2, 4, 8, 16])
    parser.add_argument("--cycles", type=int, default=3, help="ABBA cycles per cell")
    parser.add_argument("--ops", type=int, default=2048, help="total operations per trial")
    parser.add_argument("--value-bytes", type=int, default=64)
    parser.add_argument("--deletes", action="store_true")
    parser.add_argument("--think-us", type=int, default=0, help="mean exponential client pause")
    parser.add_argument("--memory", type=int, default=512)
    parser.add_argument("--native", action="store_true", help="no Docker; needs Python 3.15")
    opts = parser.parse_args()
    opts.binary, opts.sdk, opts.work = (p.resolve(strict=True) for p in (opts.binary, opts.sdk, opts.work))
    digest = hashlib.sha256(opts.binary.read_bytes()).hexdigest()
    for profile in opts.profiles:
        for clients in opts.clients:
            rows = []
            for arm in [0, 1, 1, 0] * opts.cycles:
                rows.append(trial(opts, profile, clients, arm))
                print(json.dumps(dict(rows[-1], binary=digest, think_us=opts.think_us)), flush=True)
            mid = lambda arm, key: statistics.median(r[key] for r in rows if r["arm"] == arm)
            # Adjacent pairs, in AB and BA order alternately.
            pairs = [sorted(rows[i:i + 2], key=lambda r: r["arm"]) for i in range(0, len(rows), 2)]
            wins = sum(b["ops_per_sec"] > a["ops_per_sec"] for a, b in pairs)
            print(f"{profile:8} c={clients:<3}" + "".join(
                f" {key} {mid(0, key):.0f}->{mid(1, key):.0f} ({(mid(1, key) / mid(0, key) - 1) * 100:+.1f}%)"
                for key in ("ops_per_sec", "syncs", "p50_us", "p99_us")) + f" wins {wins}/{len(pairs)}",
                file=sys.stderr, flush=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["client"]:
        print(json.dumps(client(json.loads(sys.argv[2]))))
    else:
        main()
