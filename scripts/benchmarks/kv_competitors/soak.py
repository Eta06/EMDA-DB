"""Mixed-model TLS workload, maintenance and restart in an isolated Docker lab."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import sys
import random
import threading
import time

KINDS = ("kv", "document", "sql")


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def operation(session, kind, index, rev, old, action):
    key = str(index)
    if action == "read":
        if kind == "kv":
            ok = session.kv_get(key) == (None if old is None else str(old).encode())
        elif kind == "document":
            doc = session.document_get("items", key)
            ok = doc is None if old is None else (
                type(doc) is dict and doc == {"rev": old} and type(doc["rev"]) is int)
        else:
            rows = session.sql_read("SELECT rev FROM items WHERE id = ?", [index])["rows"]
            ok = rows == [] if old is None else rows == [[old]] and type(rows[0][0]) is int
        require(ok, f"{kind} mismatch at {index}")
        return old
    if kind == "kv":
        if action == "delete":
            session.kv_delete(key)
        else:
            session.kv_put(key, str(rev).encode())
    elif kind == "document":
        if action == "delete":
            require(session.document_delete("items", key) is True, "missing document")
        elif action == "insert":
            session.document_insert("items", key, {"rev": rev})
        else:
            session.document_replace("items", key, {"rev": rev})
    else:
        if action == "delete":
            result = session.sql("DELETE FROM items WHERE id = ?", [index])
        elif action == "insert":
            result = session.sql("INSERT INTO items VALUES (?, ?)", [index, rev])
        else:
            result = session.sql("UPDATE items SET rev = ? WHERE id = ?", [rev, index])
        expected = {"delete": "deleted", "insert": "inserted", "update": "updated"}
        require(result.get("status") == expected[action]
                and type(result.get("rows")) is int and result["rows"] == 1, "SQL write mismatch")
    return None if action == "delete" else rev


def summary(counts):
    """Exact nearest ranks from microsecond frequencies, including tied samples."""
    total = sum(counts.values())
    require(total > 0, "no latency samples")
    result = {"count": total, "max_us": max(counts)}
    seen = 0
    for us in sorted(counts):
        seen += counts[us]
        if 2 * seen >= total:
            result.setdefault("p50_us", us)
        if 100 * seen >= 99 * total:
            result["p99_us"] = us
            break
    return result


def atomic_probe(admin, cycle, *, write=False):
    """Use a disjoint key set and a fresh, deterministic revision per cycle."""
    keys = [f"probe/{i:02}" for i in range(64)]
    values = [hashlib.shake_256(f"{cycle}/{key}".encode()).digest(1024) for key in keys]
    if write:
        admin.kv_put_many(list(zip(keys, values)))
    actual = admin.kv_get_many(keys)
    require(actual == values, f"atomic probe mismatch at cycle {cycle}")
    return hashlib.sha256(b"".join(actual)).hexdigest()


def exercise(args, connect, model, busy_error):
    stop = threading.Event()
    begin = 0

    def start_clock():
        nonlocal begin
        begin = time.monotonic_ns()

    gate = threading.Barrier(7, action=start_clock, timeout=15)

    def drive(worker):
        kind = KINDS[worker % 3]
        keys = range(worker // 3, args.keys, 2)
        rng = random.Random(8040 + worker)
        state = model[kind]
        samples = defaultdict(dict)
        maxima = {}
        rev = 0
        conn = connect()
        gate.wait()
        while not stop.is_set():
            with conn.open_session() as session:
                for _ in range(1024):
                    if stop.is_set():
                        break
                    rev += 1
                    hot = max(1, len(keys) // 10)
                    i = keys[rng.randrange(hot if rng.randrange(10) < 8 else len(keys))]
                    choice = rng.randrange(10)
                    action = ("read" if choice < 4 else "insert" if state[i] is None
                              else "delete" if choice == 4 else "update")
                    start = time.monotonic_ns()
                    try:
                        state[i] = operation(session, kind, i, rev, state[i], action)
                    except busy_error as error:
                        if error.code != "busy":
                            raise
                        action = "busy"
                    counts = samples[action]
                    end = time.monotonic_ns()
                    ns = end - start
                    us = ns // 1000
                    # Bound timing evidence to one interval per lane and action.
                    if action not in maxima or ns > maxima[action][1]:
                        maxima[action] = (start - begin, ns)
                    counts[us] = counts.get(us, 0) + 1
                    if action == "busy":
                        time.sleep(.01)
        require("read" in samples and "update" in samples, "participant made no progress")
        return {name: summary(values) for name, values in samples.items()}, maxima

    phases = []
    reclaim_windows = []
    probes = []
    admin = connect()
    with ThreadPoolExecutor(6) as pool:
        writers = [pool.submit(drive, i) for i in range(6)]
        try:
            gate.wait()
            for cycle in range(1, args.cycles + 1):
                for _ in range(args.interval):
                    time.sleep(1)
                    for job in writers:
                        if job.done():
                            job.result()
                            raise RuntimeError("early worker exit")
                if args.atomic_probe:
                    before = atomic_probe(admin, cycle, write=True)
                if args.profile == "economy":
                    start = time.monotonic_ns()
                    result = admin.request({"op": "economy_reclaim", "grant_bytes": 0})
                    ns = time.monotonic_ns() - start
                    phases.append(dict(seconds=ns / 1e9, result=result))
                    reclaim_windows.append((start - begin, ns))
                if args.atomic_probe:
                    probes.append([before, atomic_probe(admin, cycle)])
        finally:
            stop.set()
    outcomes = {f"{KINDS[i%3]}_{i//3}": job.result() for i, job in enumerate(writers)}
    return dict(**({"atomic_cycles": probes} if args.atomic_probe else {}),
                elapsed_seconds=(time.monotonic_ns() - begin) / 1e9, reclaims=phases,
                workers={lane: stats for lane, (stats, _) in outcomes.items()},
                timeline_ns=dict(reclaims=reclaim_windows,
                                 maxima={lane: spans for lane, (_, spans) in outcomes.items()}))


def client(args):
    from emda_db import Client, ServerError, ConnectError

    def connect():
        return Client(host="127.0.0.1", port=7443, server_name="localhost",
                      project="kvbench-disposable-test", credential="owner",
                      token=os.environ["BENCH_TOKEN"], ca_file="/ca", timeout=15)

    deadline = time.monotonic() + 15
    admin = connect()
    while True:
        try:
            admin.project_status()
            break
        except ConnectError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.1)
    path = Path("/state/model.json")
    report = {}
    if args.phase == "load":
        admin.document_create("items", {"fields": []})
        admin.sql("CREATE TABLE items (id INTEGER PRIMARY KEY, rev INTEGER NOT NULL)")
        model = {kind: [0] * args.keys for kind in KINDS}
        for start in range(0, args.keys, 512):
            with admin.open_session() as session:
                for i in range(start, min(args.keys, start + 512)):
                    for kind in KINDS:
                        operation(session, kind, i, 0, None, "insert")
        report.update(exercise(args, connect, model, ServerError))
        status = admin.project_status()
        if "economy_admission" in status:
            report["economy_admission"] = status["economy_admission"]
        path.write_text(json.dumps(model))
    else:
        model = json.loads(path.read_text())
    for start in range(0, args.keys, 512):
        with admin.open_session() as session:
            for i in range(start, min(args.keys, start + 512)):
                for kind in KINDS:
                    operation(session, kind, i, None, model[kind][i], "read")
    if args.atomic_probe:
        report["atomic_final"] = atomic_probe(admin, args.cycles)
    report.update(verified=3 * args.keys, missing={k: model[k].count(None) for k in KINDS},
                  model_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    print(json.dumps(report))


def require_restart(report):
    # Only the host loads the verifier. The client container mounts this
    # file alone and produces one result per phase.
    if __package__:
        from .verify_soak import check_verification, check_atomic, check_timeline
    else:
        from verify_soak import check_verification, check_atomic, check_timeline
    load, restart = (check_verification(report[phase]["result"], report["keys"], phase)
                     for phase in ("load", "restart"))
    require(load == restart, "model changed on restart")
    check_atomic(report)
    if "timeline_ns" in report["load"]["result"]:
        check_timeline(report["load"]["result"])


def run(args, folder):
    if __package__:
        from .docker_lab import PY, ROOT, docker, check_oom, check_runtime, sample, setup_emda
    else:
        from docker_lab import PY, ROOT, docker, check_oom, check_runtime, sample, setup_emda
    binary = Path(args.binary).resolve(strict=True)
    limits = ["--cpus=2", f"--memory={args.memory_mib}m", f"--memory-swap={args.memory_mib}m"]
    runtime = check_runtime(binary, args.emda_runtime, limits)
    server, token = setup_emda(folder, args.profile, binary, runtime=args.emda_runtime)
    if args.arenas is not None:
        # Before Docker image and command, alongside the volume arguments.
        server[:0] = ["-e", f"MALLOC_ARENA_MAX={args.arenas}"]
    config = folder / "config"
    obj = json.loads(config.read_text())
    project = obj["projects"][0]
    if args.profile == "economy":
        project.update(economy_documents=True, economy_sql=True)
        if args.admission_wait_ms is not None:
            project["economy_admission_wait_ms"] = args.admission_wait_ms
        if args.reclaim_wait_ms is not None:
            project["economy_reclaim_wait_ms"] = args.reclaim_wait_ms
    else:
        project.update(data_log_bytes=1 << 30, sql_log_bytes=1 << 30)
    config.write_text(json.dumps(obj))
    report = dict(**runtime, binary=hashlib.sha256(binary.read_bytes()).hexdigest(),
                  memory_mib=args.memory_mib, arenas=2 if args.profile == "economy" else args.arenas,
                  profile=args.profile, keys=args.keys, cycles=args.cycles, interval=args.interval)
    if args.atomic_probe:
        report["atomic_probe"] = True
    if args.reclaim_wait_ms is not None:
        report["reclaim_wait_ms"] = args.reclaim_wait_ms
    if args.admission_wait_ms is not None:
        report["admission_wait_ms"] = args.admission_wait_ms
    for phase in ("load", "restart"):
        cid = docker("run", "-d", "--network=none", *limits, *server)
        history = []
        done = threading.Event()

        def observe():
            begin = time.monotonic()
            while not done.wait(10):
                snapshot = sample(cid)
                stats = dict(line.split() for line in snapshot["memory.stat"].splitlines())
                history.append(dict(seconds=round(time.monotonic() - begin, 1),
                                    peak=int(snapshot["memory.peak"]), anon=int(stats["anon"]),
                                    file=int(stats["file"]), kernel=int(stats["kernel"])))

        pool = ThreadPoolExecutor(max_workers=1)
        monitor = pool.submit(observe)
        try:
            result = docker("run", "--rm", "--network", f"container:{cid}", "-e", "BENCH_TOKEN",
                            "-v", f"{folder}/cert:/ca:ro", "-v", f"{ROOT}/sdk/python:/sdk:ro",
                            "-v", f"{folder.parent}/state:/state", "-v", f"{Path(__file__).resolve()}:/drive.py:ro",
                            "-e", "PYTHONPATH=/sdk", PY, "python", "-B", "/drive.py", "client",
                            args.profile, "--phase", phase, "--keys", str(args.keys),
                            "--interval", str(args.interval), "--cycles", str(args.cycles),
                            *(["--atomic-probe"] if args.atomic_probe else []),
                            env=dict(os.environ, BENCH_TOKEN=token))
            done.set()
            monitor.result()
            usage = sample(cid)
            check_oom("server", usage)
            docker("stop", "--time", "30", cid)
            require(docker("inspect", "-f", "{{.State.ExitCode}}", cid) == "0", "unclean shutdown")
            report[phase] = dict(result=json.loads(result), cgroup=usage, history=history)
        except Exception:
            state = docker("inspect", "-f", "{{.State.Status}} {{.State.ExitCode}} {{.State.OOMKilled}}", cid)
            print(json.dumps(dict(phase=phase, server=state, history=history)), file=sys.stderr)
            raise
        finally:
            done.set()
            pool.shutdown(wait=True)
            docker("rm", "-fv", cid)
    require_restart(report)
    if "admission_wait_ms" in report or "economy_admission" in report["load"]["result"]:
        if __package__:
            from .verify_soak import check_admission
        else:
            from verify_soak import check_admission
        check_admission(report["load"]["result"], args.profile, args.admission_wait_ms)
    print(json.dumps(report, indent=2))


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary")
    parser.add_argument("profile", choices=("ordinary", "economy"))
    parser.add_argument("--emda-runtime", choices=("debian", "python"), default="debian",
                        help="pinned EMDA server image (python for newer glibc)")
    parser.add_argument("--memory-mib", type=int, choices=(64, 512), default=64)
    parser.add_argument("--arenas", type=int, choices=(1, 2), help="ordinary glibc arena limit")
    parser.add_argument("--admission-wait-ms", type=int,
                        help="combined economy SQL and transaction queue budget (1–500 ms)")
    parser.add_argument("--reclaim-wait-ms", type=int,
                        help="optional economy project wait for an active reclaim (0–500 ms)")
    parser.add_argument("--atomic-probe", action="store_true", help="verify 64-key writes across each cycle and restart")
    parser.add_argument("--keys", type=int, default=8192)
    parser.add_argument("--cycles", type=int, default=20)
    parser.add_argument("--interval", type=int, default=15)
    parser.add_argument("--phase", choices=("load", "restart"), default="load")
    args = parser.parse_args(argv)
    if args.admission_wait_ms is not None and (
            args.profile != "economy" or not 1 <= args.admission_wait_ms <= 500 or args.binary == "client"):
        parser.error("--admission-wait-ms requires an economy server and 1–500 ms")
    if args.reclaim_wait_ms is not None and (
            args.profile != "economy" or not 0 <= args.reclaim_wait_ms <= 500 or args.binary == "client"):
        parser.error("--reclaim-wait-ms requires an economy server and 0–500 ms")
    if args.arenas is not None and args.profile != "ordinary":
        parser.error("economy uses a fixed two-arena setting")
    if not 8 <= args.keys <= 16384 or not 1 <= args.cycles <= 120 or not 1 <= args.interval <= 60:
        parser.error("expected 8–16384 keys, 1–120 cycles and 1–60 seconds")
    return args


if __name__ == "__main__":
    options = parse_args()
    if options.binary == "client":
        client(options)
    else:
        from docker_lab import disk_scratch
        with disk_scratch() as tmp:
            root = Path(tmp)
            (root / "state").mkdir(mode=0o700)
            (root / "server").mkdir(mode=0o700)
            run(options, root / "server")
