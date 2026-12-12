"""Acceptance for `economy_documents` behind the real TLS service at 64 MiB.

One file, three roles:

  remote  (workstation)  copies the working source into a new private lab
                         directory on a Linux Docker host over SSH, runs
                         `host` there, fetches the report and removes the lab.
  host    (Linux, root)  builds emda-server in a disposable container, runs it
                         alone in a container limited to 64 MiB without swap,
                         samples its cgroup and restarts it between phases.
  client  (container)    a separate SDK client process (Python 3.15 with
                         OpenSSL 3.5) driving KV and document operations.

Usage: python3 scripts/benchmarks/economy_documents_acceptance.py remote \
           --ssh HOST --out benchmarks/results/<name>

Every write is applied to a per-key model only when acknowledged. A definite
server refusal leaves the model unchanged; any other failure accepts both the
old and attempted value and is counted separately. Nothing is retried.
"""
import argparse
import re
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tarfile
import threading
import time

BUILD_IMAGE = "rust:1-bookworm"
SERVER_IMAGE = "debian:bookworm-slim"
CLIENT_IMAGE = "python:3.15-slim-trixie"
SOURCES = ("Cargo.toml", "Cargo.lock", "src", "examples", "tests", "sdk/python")
PROJECT = "free"
COLLECTION = "items"
WORKERS = 4
DEFINITE = {"limit", "busy", "rate_limited", "unavailable", "invalid_request",
            "invalid_operation", "forbidden", "unauthorized", "not_found", "conflict"}
SCHEMA = {"fields": [
    {"path": ["owner"], "field_type": "String", "required": True, "nullable": False},
    {"path": ["rev"], "field_type": {"IntegerRange": {"min": 0, "max": 1000}},
     "required": True, "nullable": False},
    {"path": ["meta", "note"], "field_type": {"StringBytes": {"min": 0, "max": 2048}},
     "required": False, "nullable": True},
]}


# ---------------------------------------------------------------- client role

def doc(i, rev):
    body = hashlib.sha256(f"d{i}:{rev}".encode()).hexdigest() * 6
    return {"owner": f"user-{i % 17}", "rev": rev, "meta": {"note": body},
            "tags": [i, None, True], "title": f"belge ğüş {i}"}


def kv(i, rev):
    return (hashlib.sha256(f"k{i}:{rev}".encode()).digest() * 8).hex()


class Run:
    def __init__(self, args):
        sys.path.insert(0, str(args.sdk))
        import emda_db
        self.sdk = emda_db
        self.lab = args.lab
        secret = json.loads((self.lab / "client.json").read_text())
        self.port = args.port
        self.token = secret["token"]
        self.path = self.lab / "model.json"
        self.model = json.loads(self.path.read_text()) if self.path.exists() else \
            {"kv": {}, "doc": {}, "unknown": {}}
        self.lock = threading.Lock()
        self.outcomes = {"acknowledged": 0, "refused": 0, "unknown": 0}
        self.errors = {}

    def client(self):
        return self.sdk.Client(host="127.0.0.1", port=self.port, server_name="localhost",
                               project=PROJECT, credential="owner", token=self.token,
                               ca_file=str(self.lab / "cert.pem"), timeout=20)

    def note(self, error):
        name = type(error).__name__ + ":" + str(getattr(error, "code", ""))
        with self.lock:
            self.errors[name] = self.errors.get(name, 0) + 1

    def drive(self, label, ops):
        """ops: list per worker of (kind, verb, key, new_value)."""
        latencies = {}

        def work(queue):
            session = None
            try:
                for kind, verb, key, new in queue:
                    began = time.perf_counter()
                    try:
                        if session is None:
                            session = self.client().open_session()
                        if kind == "kv":
                            if verb == "delete":
                                session.kv_delete(key)
                            else:
                                session.kv_put(key, bytes.fromhex(new))
                        elif verb == "delete":
                            session.document_delete(COLLECTION, key)
                        else:
                            getattr(session, "document_" + verb)(COLLECTION, key, new)
                    except Exception as error:  # recorded, never retried
                        self.note(error)
                        definite = isinstance(error, self.sdk.ServerError) and error.code in DEFINITE
                        never_sent = isinstance(error, self.sdk.ConnectError)
                        with self.lock:
                            if definite or never_sent:
                                self.outcomes["refused"] += 1
                            else:
                                self.outcomes["unknown"] += 1
                                slot = self.model["unknown"].setdefault(
                                    f"{kind}/{key}", [self.model[kind].get(key)])
                                slot.append(new)
                        if not definite and session is not None:
                            session.close()
                            session = None
                    else:
                        with self.lock:
                            self.outcomes["acknowledged"] += 1
                            self.model[kind][key] = new
                            self.model["unknown"].pop(f"{kind}/{key}", None)
                    with self.lock:
                        latencies.setdefault(f"{kind}_{verb}", []).append(time.perf_counter() - began)
            finally:
                if session is not None:
                    session.close()

        began = time.monotonic()
        with ThreadPoolExecutor(WORKERS) as pool:
            list(pool.map(work, ops))
        return timing(label, latencies, time.monotonic() - began)

    def verify(self):
        items = [(kind, key, value) for kind in ("kv", "doc")
                 for key, value in self.model[kind].items()]
        mismatches, latencies = [], {}

        def work(part):
            session = self.client().open_session()
            try:
                for used, (kind, key, expected) in enumerate(part):
                    if used and used % 4000 == 0:
                        session.close()
                        session = self.client().open_session()
                    began = time.perf_counter()
                    try:
                        if kind == "kv":
                            actual = session.kv_get(key)
                            actual = None if actual is None else actual.hex()
                        else:
                            actual = session.document_get(COLLECTION, key)
                    except Exception as error:
                        self.note(error)
                        mismatches.append(f"{kind}/{key}:read_failed")
                        session.close()
                        session = self.client().open_session()
                        continue
                    latencies.setdefault(f"{kind}_get", []).append(time.perf_counter() - began)
                    accept = self.model["unknown"].get(f"{kind}/{key}", [expected])
                    if canonical(actual) not in [canonical(v) for v in accept]:
                        mismatches.append(f"{kind}/{key}")
            finally:
                session.close()

        began = time.monotonic()
        with ThreadPoolExecutor(WORKERS) as pool:
            list(pool.map(work, [items[w::WORKERS] for w in range(WORKERS)]))
        result = timing("verify", latencies, time.monotonic() - began)
        result.update(checked=len(items), mismatches=len(mismatches), examples=mismatches[:10],
                      expected_deletes=sum(1 for _, _, v in items if v is None))
        return result

    def expect_refusal(self, call):
        try:
            call()
        except self.sdk.ServerError as error:
            return error.code
        return "ACCEPTED"

    def concurrent_wake(self):
        key = next(k for k, v in self.model["doc"].items() if v is not None)

        def one(_):
            try:
                ok = self.client().document_get(COLLECTION, key) == self.model["doc"][key]
                return "ok" if ok else "WRONG"
            except self.sdk.ServerError as error:
                return error.code

        began = time.monotonic()
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(one, range(8)))
        return {"seconds": round(time.monotonic() - began, 3),
                "results": {r: results.count(r) for r in set(results)}}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def timing(label, latencies, seconds):
    out = {"label": label, "seconds": round(seconds, 2),
           "ops": sum(map(len, latencies.values())), "by_operation": {}}
    out["ops_per_s"] = round(out["ops"] / seconds) if seconds else 0
    for name, samples in sorted(latencies.items()):
        samples.sort()
        at = lambda q: round(samples[min(len(samples) - 1, round(q * (len(samples) - 1)))] * 1000, 2)
        out["by_operation"][name] = {"n": len(samples), "p50_ms": at(.5), "p99_ms": at(.99),
                                     "max_ms": at(1)}
    return out


def workload(records, rounds):
    """Phases of per-worker operation lists over disjoint keys."""
    def split(make):
        return [[op for i in range(w, records, WORKERS) for op in make(i)] for w in range(WORKERS)]

    yield "load", split(lambda i: [("doc", "insert", f"r{i:05}", doc(i, 0)),
                                   ("kv", "put", f"r{i:05}", kv(i, 0))])
    for rev in range(1, rounds + 1):
        yield f"churn{rev}", split(lambda i, rev=rev: [
            ("doc", "replace", f"r{i:05}", doc(i, rev)),
            ("kv", "put", f"r{i:05}", kv(i, rev))])

    def final(i):
        ops = []
        if i % 5 == 0:
            ops.append(("doc", "delete", f"r{i:05}", None))
        if i % 7 == 0:
            ops.append(("kv", "delete", f"r{i:05}", None))
        if i % 25 == 0:  # reuse a deleted document id
            ops.append(("doc", "insert", f"r{i:05}", doc(i, 999)))
        return ops

    yield "delete", split(final)


def client_main(args):
    run = Run(args)
    report = {}
    admin = run.client()
    if args.phase == "write":
        admin.document_create(COLLECTION, SCHEMA)
        report["phases"] = [run.drive(label, ops)
                            for label, ops in workload(args.records, args.rounds)]
        live = next(k for k, v in run.model["doc"].items() if v is not None)
        report["refusals"] = {
            "schema_missing_field": run.expect_refusal(
                lambda: admin.document_insert(COLLECTION, "bad-1", {"owner": "x"})),
            "schema_out_of_range": run.expect_refusal(
                lambda: admin.document_replace(COLLECTION, live, {"owner": "x", "rev": 1001})),
            "schema_wrong_type": run.expect_refusal(
                lambda: admin.document_insert(COLLECTION, "bad-2", {"owner": 5, "rev": 1})),
            "duplicate_insert": run.expect_refusal(
                lambda: admin.document_insert(COLLECTION, live, run.model["doc"][live])),
            "sql": run.expect_refusal(lambda: admin.sql_read("SELECT 1")),
            "reclaim_grant_1": run.expect_refusal(
                lambda: admin.request({"op": "economy_reclaim", "grant_bytes": 1})),
        }
        run.model["doc"].setdefault("bad-1", None)
        run.model["doc"].setdefault("bad-2", None)
        report["verify"] = run.verify()
        report["usage_before_reclaim"] = admin.project_usage().get("economy_data")
    elif args.phase == "reclaim":
        began = time.monotonic()
        try:
            report["result"] = admin.request({"op": "economy_reclaim", "grant_bytes": 0})
        except Exception as error:
            run.note(error)
            report["result"] = {"error": str(getattr(error, "code", type(error).__name__))}
        report["seconds"] = round(time.monotonic() - began, 3)
        report["usage_after"] = admin.project_usage().get("economy_data")
        report["verify"] = run.verify()
    else:  # idle wake, or first requests after a restart
        if args.phase == "idle":
            deadline = time.monotonic() + 30
            while admin.project_status()["storage"] != "closed" and time.monotonic() < deadline:
                time.sleep(0.05)
        report["storage_before_wake"] = admin.project_status()["storage"]
        report["wake"] = run.concurrent_wake()
        report["verify"] = run.verify()
        if args.phase != "idle":
            key = f"after-{args.phase}"
            report["writes"] = run.drive("post_restart", [
                [("doc", "insert", key, doc(1, 2)), ("kv", "put", key, kv(1, 2))], [], [], []])
            report["verify_after_write"] = run.verify()
    report["write_outcomes"] = run.outcomes
    report["errors"] = run.errors
    run.path.write_text(json.dumps(run.model))
    print("CLIENT " + json.dumps(report))


# ------------------------------------------------------------------ host role

def docker(*args, timeout=60):
    return subprocess.check_output(["docker", *map(str, args)], text=True, timeout=timeout,
                                   stderr=subprocess.STDOUT).strip()


class Sampler:
    """High-water marks of the server cgroup and the store files it publishes."""

    def __init__(self, container, data):
        self.group = Path(f"/sys/fs/cgroup/system.slice/docker-{container}.scope")
        self.data = data
        self.peaks = {"anon": 0, "file": 0, "current": 0, "disk": 0}
        self.last, self.runs, self.bases = {}, set(), set()
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def read(self):
        stat = dict(line.split() for line in (self.group / "memory.stat").read_text().splitlines())
        events = dict(line.split() for line in (self.group / "memory.events").read_text().splitlines())
        current = int((self.group / "memory.current").read_text())
        for name, amount in (("anon", int(stat["anon"])), ("file", int(stat["file"])),
                             ("current", current)):
            self.peaks[name] = max(self.peaks[name], amount)
        self.last = {
            "memory_max": int((self.group / "memory.max").read_text()),
            "swap_max": int((self.group / "memory.swap.max").read_text()),
            "memory_peak": int((self.group / "memory.peak").read_text()),
            "anon_now": int(stat["anon"]), "file_now": int(stat["file"]),
            "oom": int(events["oom"]), "oom_kill": int(events["oom_kill"]),
            "max_events": int(events["max"]),
        }

    def loop(self):
        while not self.stop.is_set():
            try:
                self.read()
                total = 0
                for path in self.data.rglob("*"):
                    if path.name.endswith(".emda-run"):
                        self.runs.add(path.name)
                    elif path.name.endswith(".emda-base"):
                        self.bases.add(path.name)
                    total += path.stat().st_size
                self.peaks["disk"] = max(self.peaks["disk"], total)
            except (OSError, KeyError, ValueError):
                pass  # files are replaced concurrently
            self.stop.wait(0.02)

    def finish(self):
        try:
            self.read()
        except OSError:
            pass
        self.stop.set()
        self.thread.join()
        mib = lambda value: round(value / 2**20, 2)
        last = dict(self.last)
        for name in ("memory_max", "swap_max", "memory_peak", "anon_now", "file_now"):
            if name in last:
                last[name + "_mib"] = mib(last.pop(name))
        return {**last, **{f"sampled_peak_{k}_mib": mib(v) for k, v in self.peaks.items()},
                "delta_runs_seen": len(self.runs), "bases_seen": len(self.bases)}


class Server:
    def __init__(self, lab, tag):
        self.name = f"{lab.name}-{tag}".replace(".", "-")
        self.container = docker(
            "run", "-d", "--name", self.name, "--memory=64m", "--memory-swap=64m", "--cpus=2",
            "--network", "host", "-e", "EMDA_PROBE_DELTA_TIMELINE=1", "-v", f"{lab}:/lab",
            SERVER_IMAGE, "/lab/emda-server", "/lab/server.json")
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
        self.sampler = Sampler(self.container, lab / "projects" / PROJECT / "data")

    def stop(self, kill=False):
        memory = self.sampler.finish()
        oom_killed = docker("inspect", "--format", "{{.State.OOMKilled}}", self.container)
        docker("kill" if kill else "stop", self.container, timeout=90)
        code = int(docker("inspect", "--format", "{{.State.ExitCode}}", self.container))
        lines = docker("logs", self.container).splitlines()
        docker("rm", self.container)
        steps = [line for line in lines if line.startswith("DELTA_TIMELINE step")]
        return {
            "stop": "SIGKILL" if kill else "graceful", "exit_code": code,
            "oom_killed_flag": oom_killed, "cgroup": memory,
            "economy_stats": [json.loads(line.split(" ", 1)[1]) for line in lines
                              if line.startswith("ECONOMY_STATS ")],
            "maintenance": {kind: sum(f"Ok({kind}" in line for line in steps)
                            for kind in ("Merged", "Folded", "Stale")},
            "maintenance_errors": sum("outcome=Err" in line for line in steps),
            "other_server_lines": [line for line in lines if not line.startswith(
                ("READY ", "ECONOMY_STATS ", "DELTA_TIMELINE "))][:20],
        }


def host_main(args):
    lab = args.lab.resolve()
    os.chmod(lab, 0o700)
    source = lab / "src-copy"
    name = lab.name.replace(".", "-")
    report = {"label": "economy_documents acceptance, 64 MiB, no swap", "status": "incomplete",
              "records": args.records, "rounds": args.rounds, "client_workers": WORKERS,
              "kernel": os.uname().release, "cpus_host": os.cpu_count(),
              "limits": {"memory": "64m", "memory_swap": "64m", "cpus": 2}}
    pulled = subprocess.run(["docker", "image", "inspect", CLIENT_IMAGE],
                            capture_output=True).returncode != 0
    server = None
    try:
        if pulled:
            docker("pull", "-q", CLIENT_IMAGE, timeout=180)
        began = time.monotonic()
        build = docker(
            "run", "--rm", "--name", f"{name}-build", "-v", f"{lab}:/lab", "-w", "/lab/src-copy",
            "-e", "CARGO_HOME=/lab/cargo", "-e", "CARGO_TARGET_DIR=/lab/target", BUILD_IMAGE,
            "sh", "-c", "rustc -V && cargo build --release --locked --features server "
                        "--bin emda-server 2>&1 | tail -5", timeout=480)
        report["build"] = {"seconds": round(time.monotonic() - began, 1),
                           "rustc": build.splitlines()[0], "profile": "release"}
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
        token = secrets.token_hex(32)
        (lab / "client.json").write_text(json.dumps({"token": token}))
        project = {
            "id": PROJECT, "max_in_flight": 16, "idle_timeout_ms": 2000,
            "max_live_keys_per_store": 2048, "data_log_bytes": 256 << 10,
            "sql_log_bytes": 64 << 10, "economy_data_bytes": 64 << 20, "economy_documents": True,
            "credentials": [{"id": "owner", "role": "admin", "expires_unix_seconds": 4102444800,
                             "token_sha256": hashlib.sha256(bytes.fromhex(token)).hexdigest()}],
        }
        (lab / "server.json").write_text(json.dumps({
            "bind": "127.0.0.1:0", "data_root": "/lab/projects", "tls_cert": "/lab/cert.pem",
            "tls_key": "/lab/key.pem", "max_connections": 32, "max_concurrent_wakes": 4,
            "max_queued_wakes": 8, "timeout_ms": 15000, "projects": [project]}))
        report["server_project"] = {k: v for k, v in project.items() if k != "credentials"}

        def client(phase):
            output = docker(
                "run", "--rm", "--name", f"{name}-client-{phase}", "--network", "host",
                "-e", "PYTHONDONTWRITEBYTECODE=1", "-v", f"{lab}:/lab", CLIENT_IMAGE,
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
        # The image was absent before this run, so it is ours to remove.
        if pulled:
            subprocess.run(["docker", "image", "rm", CLIENT_IMAGE], capture_output=True)
        report["client_image_pulled_and_removed"] = pulled
    print("REPORT " + json.dumps(report).replace(str(lab), "<lab>"))


def failures(report):
    found = []
    for phase in ("write", "reclaim", "idle", "restart_graceful", "restart_after_kill"):
        part = report[phase]
        for key in ("verify", "verify_after_write"):
            if part.get(key, {}).get("mismatches"):
                found.append(f"{phase}: {part[key]['mismatches']} {key} mismatches")
        if part["errors"]:
            found.append(f"{phase}: client errors {part['errors']}")
        if "wake" in part and set(part["wake"]["results"]) - {"ok", "busy"}:
            found.append(f"{phase}: wake {part['wake']['results']}")
    for check, code in report["write"]["refusals"].items():
        if code == "ACCEPTED":
            found.append(f"refusal check accepted: {check}")
    if "error" in report["reclaim"]["result"]:
        found.append("grant-0 reclaim failed")
    if report["idle"]["storage_before_wake"] != "closed":
        found.append("idle close not observed")
    for number, server in enumerate(report["servers"], 1):
        cgroup = server["cgroup"]
        if cgroup.get("oom") or cgroup.get("oom_kill") or server["oom_killed_flag"] == "true":
            found.append(f"server{number}: OOM")
        if server["stop"] == "graceful" and server["exit_code"] != 0:
            found.append(f"server{number}: exit {server['exit_code']}")
        if server["maintenance_errors"] or any(s["worker_errors"] for s in server["economy_stats"]):
            found.append(f"server{number}: maintenance errors")
    if not any(s["cgroup"]["delta_runs_seen"] for s in report["servers"]):
        found.append("no delta publish observed")
    return found


# ---------------------------------------------------------------- remote role

def remote_main(args):
    repo = Path(__file__).resolve().parents[2]
    archive = io.BytesIO()
    manifest = {}

    def keep(info):
        if "__pycache__" in info.name or info.name.rsplit("/", 1)[-1].startswith("."):
            return None
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        return info

    with tarfile.open(fileobj=archive, mode="w:gz") as tar:
        if args.rev:
            # A committed revision, unaffected by edits in progress in the checkout.
            committed = subprocess.check_output(
                ["git", "-C", repo, "archive", "--format=tar", args.rev, "--", *SOURCES])
            with tarfile.open(fileobj=io.BytesIO(committed)) as source:
                for member in source.getmembers():
                    data = source.extractfile(member) if member.isfile() else None
                    member.name = f"src-copy/{member.name}"
                    tar.addfile(member, data)
        else:
            for entry in SOURCES:
                tar.add(repo / entry, f"src-copy/{entry}", filter=keep)
        tar.add(Path(__file__).resolve(), "harness.py", filter=keep)
    with tarfile.open(fileobj=io.BytesIO(archive.getvalue())) as tar:
        for member in tar.getmembers():
            if member.isfile():
                manifest[member.name.removeprefix("src-copy/")] = \
                    hashlib.sha256(tar.extractfile(member).read()).hexdigest()
    git = lambda *a: subprocess.check_output(["git", "-C", repo, *a], text=True).strip()
    provenance = {
        "git_commit": git("rev-parse", args.rev or "HEAD"),
        "modified_in_source": [] if args.rev else
            git("status", "--porcelain", "--", *SOURCES).splitlines(),
        "project_rs_sha256": manifest["src/bin/emda_server/project.rs"],
        "harness_sha256": manifest["harness.py"],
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

    lab = ssh("umask 077; mktemp -d /var/tmp/emda-docaccept.XXXXXXXX", timeout=30).decode().strip()
    if not re.fullmatch(r"/var/tmp/emda-docaccept\.[A-Za-z0-9]{8}", lab):
        raise SystemExit("unexpected lab directory")
    try:
        ssh(f"tar -xzf - -C {lab} --no-same-owner", input=archive.getvalue(), timeout=120)
        output = ssh(f"timeout -s INT 420 python3 -B {lab}/harness.py host --lab {lab} "
                     f"--records {args.records} --rounds {args.rounds}", timeout=440).decode()
        line = [l for l in output.splitlines() if l.startswith("REPORT ")][-1]
        report = {**provenance, **json.loads(line[7:])}
    finally:
        name = lab.rsplit("/", 1)[1].replace(".", "-")
        left = ssh(f"docker ps -aq --filter name=^{name}- | xargs -r docker rm -f >/dev/null; "
                   f"rm -rf -- {lab}; docker ps -aq --filter name=^{name}- | wc -l; "
                   f"test -e {lab} && echo present || echo removed", timeout=90).decode().split()
        print("cleanup: containers_left=%s lab=%s" % tuple(left))
    report["cleanup"] = {"containers_left": int(left[0]), "lab": left[1]}
    (out / "report.json").write_text(json.dumps(report, indent=1) + "\n")
    print(json.dumps({k: report.get(k) for k in ("status", "failures", "harness_error")}))
    if report["status"] != "pass":
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("role", choices=("remote", "host", "client"))
    parser.add_argument("--ssh")
    parser.add_argument("--rev", help="package this commit instead of the working source")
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
    {"remote": remote_main, "host": host_main, "client": client_main}[args.role](args)


if __name__ == "__main__":
    main()
