"""Single-worker, multi-project admission and idle drill in a disposable Linux lab."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time


def drive(phase):
    from emda_db import Client, ServerError, ConnectError
    tokens = json.loads(os.environ["TRIAL_TOKENS"])

    def connect(i, credential=None):
        return Client(host="127.0.0.1", port=7443, server_name="localhost",
                      project=f"t{i}", credential="owner", token=tokens[i if credential is None else credential],
                      ca_file="/ca", timeout=10)

    def check(condition, msg):
        if not condition:
            raise RuntimeError(msg)

    pages = int(os.environ.get("PAGES", "0"))

    def page(i, number):
        return hashlib.shake_256(f"tenant/{i}/{number}".encode()).digest(65536)

    def verify(i, session):
        check(session.kv_get("items") == f"p{i}".encode(), "key isolation")
        for number in range(pages):
            check(session.kv_get(f"page/{number}") == page(i, number), "page isolation")
        check(session.document_get("items", "1") == {"tenant": i}, "document isolation")
        check(session.sql_read("SELECT tenant FROM items WHERE id = 1")["rows"] == [[i]], "SQL isolation")

    def closed():
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            states = [connect(i).project_status()["storage"] for i in range(len(tokens))]
            if set(states) == {"closed"}:
                return
            time.sleep(.05)
        raise RuntimeError(f"projects failed to sleep: {states}")

    deadline = time.monotonic() + 15
    while True:
        try:
            connect(0).project_status()
            break
        except ConnectError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.05)
    closed()
    ids = range(len(tokens))
    shutdown = os.environ.get("OPEN_SHUTDOWN") == "1"
    if phase == "load":
        for i in ids:
            with connect(i).open_session() as session:
                session.kv_put("items", f"p{i}".encode())
                for number in range(pages):
                    session.kv_put(f"page/{number}", page(i, number))
                session.document_create("items", {"fields": []})
                session.document_insert("items", "1", {"tenant": i})
                session.sql("CREATE TABLE items (id INTEGER PRIMARY KEY, tenant INTEGER)")
                session.sql("INSERT INTO items VALUES (1, ?)", [i])
                verify(i, session)
        if not shutdown:
            closed()
    if shutdown:
        if phase == "restart":
            for i in ids:
                with connect(i).open_session() as session:
                    verify(i, session)
        states = [connect(i).project_status()["storage"] for i in ids]
        check(set(states) == {"open"}, "not all projects open before SIGTERM")
        print(json.dumps(dict(open_projects=len(states), verified=len(states))))
        return
    for i in ids:
        try:
            connect(i, (i+1) % len(tokens)).kv_get("items")
        except ServerError as error:
            check(error.code == "unauthorized", "wrong denial")
        else:
            raise RuntimeError("accepted neighboring credential")
    check(all(connect(i).project_status()["storage"] == "closed" for i in ids),
          "unauthorized call woke storage")

    report = {"cross_project_denials": len(tokens), "bursts": []}
    for wave in range(3):
        gate = threading.Barrier(len(tokens), timeout=15)

        def wake(i):
            with connect(i).open_session() as session:
                gate.wait()
                start = time.monotonic()
                try:
                    value = session.kv_get("items")
                    check(value == f"p{i}".encode(), "wrong wake value")
                    status = "ok"
                except ServerError as error:
                    if error.code != "busy":
                        raise
                    status = "busy"
                return status, round(1000 * (time.monotonic() - start), 2)

        with ThreadPoolExecutor(len(tokens)) as pool:
            reads = list(pool.map(wake, ids))
        check(any(s == "ok" for s, _ in reads), "no progress")
        # A sequential sweep can outlast the 500 ms idle timeout. Record
        # explicit busy refusals during verification separately from the
        # single-attempt synchronized burst. All checks here are read-only.
        verify_busy = []
        for i in ids:
            deadline = time.monotonic() + 2
            while True:
                try:
                    with connect(i).open_session() as session:
                        verify(i, session)
                    break
                except ServerError as error:
                    if error.code != "busy" or time.monotonic() >= deadline:
                        raise
                    verify_busy.append(i)
                    time.sleep(.01)
        end = time.monotonic()
        closed()
        report["bursts"].append(dict(reads=reads, verify_busy=verify_busy, idle_seconds=round(time.monotonic()-end, 3)))
    if os.getenv("PRESSURE") == "1":
        if phase == "restart":
            report["restored"] = [int(connect(i % 2).kv_get(f"burst/{i}")) for i in range(8)]
            closed()
        with ExitStack() as stack:
            # Hold authenticated TLS sessions idle, with no active transaction.
            parked = [stack.enter_context(connect(i).open_session()) for i in range(16)]
            for session in parked:
                check(session.project_status()["storage"] == "closed", "status woke storage")
            neighbors = [stack.enter_context(connect(i).open_session()) for i in range(2, 24)]
            for i, session in enumerate(neighbors, 2):
                verify(i, session)
            writers = [stack.enter_context(connect(i % 2).open_session()) for i in range(8)]
            gate = threading.Barrier(30, timeout=10)
            def burst(index):
                noisy = index < 8
                target = index % 2 if noisy else index - 6
                session = writers[index] if noisy else neighbors[index - 8]
                # Use independent keys on the two busy projects. Neighbors read their own data.
                gate.wait()
                durations = []
                busy = 0
                last = None
                for step in range(512 if noisy else 128):
                    start = time.monotonic_ns()
                    try:
                        if noisy:
                            session.kv_put(f"burst/{index}", str(step).encode())
                            last = step
                        else:
                            check(session.kv_get("items") == f"p{target}".encode(), "tenant mismatch")
                    except ServerError as exc:
                        if exc.code != "busy":
                            raise
                        busy += 1
                        continue
                    durations.append((time.monotonic_ns()-start)//1000)
                check(bool(durations), "client starved")
                if noisy:
                    check(session.kv_get(f"burst/{index}") == str(last).encode(), "lost write")
                durations.sort()
                return dict(project=target, write=noisy, ok=len(durations), busy=busy,
                            last_ack=last, p99_us=durations[(len(durations)*99-1)//100], max_us=durations[-1])
            with ThreadPoolExecutor(30) as pool:
                report["pressure"] = list(pool.map(burst, range(30)))
            # Idle sessions expire between frames after at most one second.
            # Observe EOF directly, without sending a new request on a stale socket.
            for session in parked:
                session._stream.settimeout(2)
                check(session._stream.recv(1) == b"", "unexpected idle session data")
            report["idle_eof"] = len(parked)
        closed()
    print(json.dumps(report))


def joined_workers(output, expected):
    stats = [json.loads(line.removeprefix("ECONOMY_STATS "))
             for line in output.splitlines() if line.startswith("ECONOMY_STATS ")]
    if len(stats) != expected or any(item["worker_errors"] != 0 for item in stats):
        raise RuntimeError("missing, repeated or failed maintenance worker shutdown")
    return len(stats)


def run(binary, folder, pressure, projects=24, pages=0, queued=4, open_shutdown=False):
    from docker_lab import PY, ROOT, check_oom, docker, sample, setup_emda
    server, _ = setup_emda(folder, "economy", binary)
    cfg = folder / "config"
    obj = json.loads(cfg.read_text())
    project = obj["projects"][0]
    tokens = [secrets.token_hex(32) for _ in range(projects)]
    obj.update(projects=[], max_connections=max(64, projects), max_concurrent_wakes=2,
               max_queued_wakes=queued, max_total_wake_weight=2)
    for i, token in enumerate(tokens):
        config = json.loads(json.dumps(project))
        config.update(id=f"t{i}", idle_timeout_ms=120000 if open_shutdown else 500, wake_weight=1+i%2)
        if i%2:
            config.update(economy_documents=True, economy_sql=True)
        else:
            del config["economy_data_bytes"]
        config["credentials"][0]["token_sha256"] = hashlib.sha256(bytes.fromhex(token)).hexdigest()
        obj["projects"].append(config)
    cfg.write_text(json.dumps(obj))
    report = dict(projects=projects, max_queued_wakes=queued, pages_per_project=pages,
                  binary=hashlib.sha256(binary.read_bytes()).hexdigest())
    for phase in ("load", "restart"):
        cid = docker("run", "-d", "--network=none", "--cpus=2", "--memory=64m",
                     "--memory-swap=64m", *server)
        try:
            result = docker("run", "--rm", "--network", f"container:{cid}", "-e", f"PAGES={pages}", "-e", f"OPEN_SHUTDOWN={int(open_shutdown)}",
                            "-e", "TRIAL_TOKENS", "-e", f"PRESSURE={int(pressure)}",
                            "-v", f"{folder}/cert:/ca:ro", "-v", f"{ROOT}/sdk/python:/sdk:ro",
                            "-v", f"{Path(__file__).resolve()}:/drive.py:ro", "-e", "PYTHONPATH=/sdk",
                            PY, "python", "-B", "/drive.py", "client", phase,
                            env=dict(os.environ, TRIAL_TOKENS=json.dumps(tokens)))
            sample_after = sample(cid)
            check_oom("fleet", sample_after)
            if open_shutdown:
                joined_workers(docker("logs", cid, stderr=subprocess.STDOUT), 0)
            start = time.monotonic()
            docker("stop", "--time", "15", cid)
            elapsed = time.monotonic() - start
            if docker("inspect", "-f", "{{.State.ExitCode}}", cid) != "0":
                raise RuntimeError("unclean shutdown")
            report[phase] = dict(result=json.loads(result), cgroup=sample_after)
            if open_shutdown:
                count = joined_workers(docker("logs", cid, stderr=subprocess.STDOUT), projects // 2)
                report[phase].update(stop_ms=round(elapsed * 1000, 2), joined_workers=count)
        finally:
            docker("rm", "-fv", cid)
    if pressure:
        original = report["load"]["result"]["pressure"][:8]
        if report["restart"]["result"]["restored"] != [item["last_ack"] for item in original]:
            raise RuntimeError("restart lost an acknowledged value")
    print(json.dumps(report, indent=2))


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--open-shutdown", action="store_true",
                       help="stop with all projects open, count worker joins and verify after restart")
    modes.add_argument("--pressure", action="store_true",
                        help="stress the first 24 projects after all-project wake checks")
    parser.add_argument("--queued-wakes", type=int, default=4)
    parser.add_argument("--projects", type=int, default=24)
    parser.add_argument("--pages", type=int, default=0,
                        help="additional 64 KiB binary values per project")
    args = parser.parse_args(argv)
    if not 24 <= args.projects <= 128 or not 0 <= args.pages <= 16:
        parser.error("expected 24–128 projects and 0–16 pages")
    if not 0 <= args.queued_wakes <= 128:
        parser.error("expected 0–128 queued wakes")
    return args


if __name__ == "__main__":
    if sys.argv[1:2] == ["client"]:
        drive(sys.argv[2])
    else:
        args = parse_args(sys.argv[1:])
        from docker_lab import disk_scratch
        with disk_scratch() as temporary:
            run(args.binary.resolve(strict=True), Path(temporary), args.pressure, args.projects, args.pages,
                args.queued_wakes, args.open_shutdown)
