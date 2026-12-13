"""KV (and optional auto-idle + SQL/documents) acceptance for the EMDA-DB economy profile.

Runs as root on a Linux host with systemd, cgroup v2 and OpenSSL. Traffic
flows through the full Harbor entry path:

  client TLS -> emda-server harbor-ingress -> deploy/harbor/route.py (Unix
  socket) -> systemd unit emda-server-economy@<id>.service (emda-server
  --single-project, 64 MiB MemoryMax, swap disabled, running as nobody)

Default mode (without --auto-idle-seconds) preserves the original KV acceptance:
grow (distinct keys), churn (updates and deletes), operator reclaim with a
disk-peak sampler, graceful worker stop via systemctl followed by router-driven
wake on the next request, exact verification of every key against the per-key
acknowledgement model, and (if any writes were refused before reclaim) rewriting
those refused keys and verifying again.

Optional --auto-idle-seconds mode additionally enables economy_documents and
economy_sql, runs same-name SQL/document/KV checks through ingress (including
scoped credential isolation and refusals), waits for route.py to automatically
stop the idle worker (no manual systemctl stop), proves its cgroup and process
are gone, checks denied operations while asleep, wakes it via concurrent independent project_status clients through
ingress, proves exactly one new worker starts, and verifies the full KV,
document, and SQL ACK state after automatic wake.

--compare-reads N adds four full verification passes with fresh TLS sessions
per client after normal verification. Latencies refer to whole requests, and
worker CPU time excludes ingress, router and client processes.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import economy_tls_acceptance as base  # noqa: E402


def token_sha256(token_hex):
    return hashlib.sha256(bytes.fromhex(token_hex)).hexdigest()


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


WORKER_IDENTITIES = {
    "rsa2048": ["rsa:2048"],
    "p256": ["ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-pkeyopt", "ec_param_enc:named_curve"],
    "mldsa65": ["ML-DSA-65"],
}


def generate_cert(cert_path, key_path, identity="rsa2048"):
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", *WORKER_IDENTITIES[identity], "-nodes", "-days", "1",
            "-subj", "/CN=localhost",
            "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
            # rustls (the ingress) rejects a CA certificate used as a server
            # certificate, which openssl's default self-signed one is.
            "-addext", "basicConstraints=critical,CA:FALSE",
            "-keyout", str(key_path),
            "-out", str(cert_path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def write_private(path, text, uid=None, gid=None):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        if uid is not None or gid is not None:
            os.fchown(fd, -1 if uid is None else uid, -1 if gid is None else gid)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = None
            handle.write(text)
    finally:
        if fd is not None:
            os.close(fd)


def systemctl(*args, timeout=60, check=True):
    return subprocess.run(
        ["systemctl", "--no-ask-password", *map(str, args)],
        check=check,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def systemctl_prop(unit, prop):
    return systemctl("show", f"--property={prop}", "--value", unit).stdout.strip()


def systemctl_props(unit, *props):
    """Fetch multiple systemd unit properties in a single systemctl show call."""
    out = systemctl("show", *(f"--property={prop}" for prop in props), unit).stdout
    result = {}
    for line in out.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            result[key] = value
    return result


def worker_pids_for_config(worker_config_path, proc_root=Path("/proc")):
    """Return sorted PIDs whose /proc/<pid>/cmdline contains worker_config_path."""
    needle = str(worker_config_path).encode("utf-8")
    pids = []
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return pids
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if needle in cmdline.split(b"\0"):
            pids.append(int(entry.name))
    return sorted(pids)


def pid_exists(pid, proc_root=Path("/proc")):
    """Return True if pid is still present in proc_root or the process table."""
    if pid <= 0:
        return False
    if (proc_root / str(pid)).exists():
        return True
    if proc_root != Path("/proc"):
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def read_cgroup_pids(cgroup_path):
    """Return sorted integer PIDs currently listed in cgroup.procs."""
    procs = cgroup_path / "cgroup.procs"
    if not procs.is_file():
        return []
    return sorted(int(line) for line in procs.read_text().splitlines() if line.strip())


def unit_cgroup_dir(unit):
    # systemd places instances of "name@" units in system-<name>.slice.
    prefix = unit.split("@", 1)[0]
    escaped = subprocess.run(["systemd-escape", prefix], check=True, capture_output=True,
                             text=True).stdout.strip()
    return Path(f"/sys/fs/cgroup/system.slice/system-{escaped}.slice/{unit}")


def cgroup_snapshot(group):
    if not group.is_dir():
        return {"missing": str(group)}
    stat = dict(line.split() for line in (group / "memory.stat").read_text().splitlines())
    events = dict(line.split() for line in (group / "memory.events").read_text().splitlines())
    pid, = read_cgroup_pids(group)
    nofile = next(line.split()[3:5] for line in Path(f"/proc/{pid}/limits").read_text().splitlines()
                  if line.startswith("Max open files"))
    cpu = dict(line.split() for line in (group / "cpu.stat").read_text().splitlines())
    snapshot = {
        "pid": pid,
        "nofile": nofile,
        "cpu_max": (group / "cpu.max").read_text().strip(),
        "cpu_usage_usec": int(cpu["usage_usec"]),
        "cpu_throttled_usec": int(cpu["throttled_usec"]),
        "tasks_max": (group / "pids.max").read_text().strip(),
        "max_bytes": (group / "memory.max").read_text().strip(),
        "swap_max": (group / "memory.swap.max").read_text().strip(),
        "peak_mib": int((group / "memory.peak").read_text()) / 2**20,
        "anon_mib": int(stat["anon"]) / 2**20,
        "file_mib": int(stat["file"]) / 2**20,
        "oom": int(events["oom"]),
        "oom_kill": int(events["oom_kill"]),
        "max_events": int(events["max"]),
    }
    high = group / "memory.high"
    if high.is_file():
        snapshot["high_bytes"] = high.read_text().strip()
    return snapshot


class AnonSampler:
    """Samples the worker unit's anonymous memory every 20 ms (high-water)."""

    def __init__(self, group):
        self.path = group / "memory.stat"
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
                # The unit cgroup does not exist until the router wakes the worker.
                pass
            self.stop.wait(0.02)

    def finish(self):
        self.stop.set()
        self.thread.join()
        return round(self.peak / 2**20, 1)


def drive(make_client, indices, action, sessions=False):
    began = time.monotonic()
    latencies, errors, slow, failed = [], {}, [], []
    client = make_client()
    session = None
    try:
        for position, i in enumerate(indices):
            start = time.perf_counter_ns()
            if sessions and position % 8192 == 0:
                if session is not None:
                    session.close()
                session = client.open_session()
            try:
                if action(session if sessions else client, i) is base.SKIP:
                    continue
            except Exception as error:  # recorded, never retried
                name = type(error).__name__ + ":" + str(getattr(error, "code", ""))
                errors[name] = errors.get(name, 0) + 1
                failed.append(i)
            elapsed = time.perf_counter_ns() - start
            latencies.append(elapsed)
            if elapsed >= base.SLOW_MS * 1_000_000:
                slow.append({
                    "end_unix_ms": time.time_ns() // 1_000_000,
                    "ms": round(elapsed / 1e6, 1),
                })
    finally:
        if session is not None:
            session.close()
    return latencies, errors, slow, time.monotonic() - began, failed


def phase(make_client, worker_slices, action, cgroup_path, failed_out=None, *, sessions=False):
    sampler = AnonSampler(cgroup_path)
    begin = time.monotonic()
    with ThreadPoolExecutor(len(worker_slices)) as pool:
        results = list(pool.map(lambda indices: drive(make_client, indices, action, sessions), worker_slices))
    seconds = time.monotonic() - begin
    anon_peak = sampler.finish()
    latencies = [sample for result in results for sample in result[0]]
    slow = sorted((s for result in results for s in result[2]), key=lambda s: -s["ms"])
    errors = {}
    finish = sorted(result[3] for result in results)
    client_p99 = sorted(p for p in (base.percentile(result[0], .99) for result in results)
                        if p is not None)
    fairness = {
        "client_seconds_min_med_max": [
            round(finish[0], 2),
            round(finish[len(finish) // 2], 2),
            round(finish[-1], 2),
        ],
        "client_p99_ms_min_med_max": [
            round(client_p99[0], 1),
            round(client_p99[len(client_p99) // 2], 1),
            round(client_p99[-1], 1),
        ] if client_p99 else [],
        "p999_ms": base.percentile(latencies, .999),
    }
    if failed_out is not None:
        for result in results:
            failed_out.update(result[4])
    for _, result_errors, _, _, _ in results:
        for name, count in result_errors.items():
            errors[name] = errors.get(name, 0) + count
    return {
        "seconds": round(seconds, 2),
        "elapsed_seconds": seconds,
        "calls": len(latencies),
        "ops_per_s": round(len(latencies) / seconds) if seconds > 0 else 0,
        "p50_ms": base.percentile(latencies, .5),
        "p99_ms": base.percentile(latencies, .99),
        "max_ms": base.percentile(latencies, 1.0),
        "errors": errors,
        "anon_peak_mib": anon_peak,
        "fairness": fairness,
        "slow_requests": len(slow),
        "slowest": slow[:10],
    }


def stop_process(proc, logs=(), timeout=10):
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    for handle in logs:
        try:
            handle.close()
        except OSError:
            pass


def start_router(
    deploy_dir, sdk_dir, project_config, route_config, socket_path,
    lock_dir, stdout_log, stderr_log, timeout=30,
):
    env = os.environ.copy()
    pythonpath = [str(deploy_dir), str(sdk_dir)]
    if env.get("PYTHONPATH"):
        pythonpath.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(pythonpath)

    out_handle = stdout_log.open("wb")
    err_handle = stderr_log.open("wb")
    proc = subprocess.Popen(
        [
            sys.executable,
            str(deploy_dir / "route.py"),
            "--systemd",
            str(project_config),
            str(route_config),
            str(socket_path),
            str(lock_dir),
        ],
        stdout=out_handle,
        stderr=err_handle,
        env=env,
    )
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            try:
                if stat.S_ISSOCK(socket_path.lstat().st_mode):
                    return proc, (out_handle, err_handle)
            except FileNotFoundError:
                pass
            if proc.poll() is not None:
                err_text = stderr_log.read_text(encoding="utf-8", errors="replace").strip()
                raise RuntimeError(f"route.py exited ({proc.returncode}): {err_text}")
            time.sleep(0.05)
        raise TimeoutError("route.py did not create its socket in time")
    except BaseException:
        stop_process(proc, (out_handle, err_handle), timeout=5)
        raise


def start_ingress(binary, config_path, stdout_log, stderr_log, timeout=30):
    out_handle = stdout_log.open("wb")
    err_handle = stderr_log.open("wb")
    proc = subprocess.Popen(
        [str(binary), "harbor-ingress", str(config_path)],
        stdout=out_handle,
        stderr=err_handle,
    )
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            text = stdout_log.read_text(encoding="utf-8", errors="replace")
            for line in text.splitlines():
                if line.startswith("READY 127.0.0.1:"):
                    return proc, int(line.rsplit(":", 1)[1]), (out_handle, err_handle)
            if proc.poll() is not None:
                err_text = stderr_log.read_text(encoding="utf-8", errors="replace").strip()
                raise RuntimeError(f"harbor-ingress exited ({proc.returncode}): {err_text}")
            time.sleep(0.05)
        raise TimeoutError("harbor-ingress did not report READY in time")
    except BaseException:
        stop_process(proc, (out_handle, err_handle), timeout=5)
        raise


def journal_diagnostics(unit):
    try:
        result = subprocess.run(
            ["journalctl", "-q", "-u", unit, "-o", "cat", "--no-pager"],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return [], []
    stats, notes = [], []
    for line in result.stdout.splitlines():
        if line.startswith("ECONOMY_STATS "):
            try:
                stats.append(json.loads(line.split(" ", 1)[1]))
            except ValueError:
                pass
        if "reclaim" in line:
            notes.append(line)
    return stats, notes


def sample_disk_peak(project_dir, stop_event, peak):
    # Everything reclaim can write next to the store: the store, the sibling,
    # its own stage, the marker and any other stage.
    while not stop_event.is_set():
        total = 0
        try:
            entries = list(project_dir.iterdir())
        except OSError:
            entries = []
        for entry in entries:
            if entry.name == "sql":
                continue
            try:
                if entry.is_dir():
                    total += sum(p.stat().st_size for p in entry.rglob("*") if p.is_file())
                else:
                    total += entry.stat().st_size
                peak["entries"].add(entry.name)
            except OSError:
                pass
        peak["bytes"] = max(peak["bytes"], total)
        stop_event.wait(0.005)


def partition_keys(total_keys, clients):
    return [range(i * total_keys // clients, (i + 1) * total_keys // clients)
            for i in range(clients)]


def run_verify(make_client, key_slices, total_keys, cgroup_path, *, sessions=False):
    mismatches, unknown_seen = [], []
    lock = threading.Lock()

    def verify_op(client, i):
        actual = client.kv_get(f"{i:010x}")
        if i in base.UNKNOWN:
            with lock:
                unknown_seen.append(i)
                if actual not in base.UNKNOWN[i]:
                    mismatches.append(i)
        elif actual != base.MODEL.get(i):
            with lock:
                mismatches.append(i)

    result = phase(make_client, key_slices, verify_op, cgroup_path, sessions=sessions)
    result["mismatches"] = len(mismatches)
    result["unknown_keys"] = len(unknown_seen)
    result["not_intended_final"] = sum(
        1 for i in range(total_keys)
        if base.MODEL.get(i) != (None if base.deleted(i, 1) else base.value(i, 1))
    )
    return result


def compare_reads(make_client, key_slices, group, width):
    """ABBA full passes on the same post-wake worker, with fresh sessions per pass."""
    if base.UNKNOWN:
        raise RuntimeError("cannot compare reads with unresolved writes")
    total = sum(map(len, key_slices))
    trials = []
    initial = cgroup_snapshot(group)
    for size in (1, width, width, 1):
        # Each client gets contiguous ranges including a possibly short tail.
        def chunks(indices, step):
            for offset in range(0, len(indices), step):
                yield indices[offset:offset + step]

        def check(reader, indices):
            keys = [f"{i:010x}" for i in indices]
            values = [reader.kv_get(keys[0])] if size == 1 else reader.kv_get_many(keys)
            if values != [base.MODEL.get(i) for i in indices]:
                raise ValueError("read mismatch")

        before = cgroup_snapshot(group)
        result = phase(make_client, [chunks(part, size) for part in key_slices],
                       check, group, sessions=True)
        after = cgroup_snapshot(group)
        if initial["pid"] != before["pid"] or before["pid"] != after["pid"]:
            raise RuntimeError("worker changed during read comparison")
        cpu = after["cpu_usage_usec"] - before["cpu_usage_usec"]
        if cpu <= 0:
            raise RuntimeError("invalid worker CPU sample")
        result.update({
            "max_keys_per_request": size, "worker_pid": after["pid"],
            "worker_cpu_usec": cpu, "worker_peak_mib_to_date": after["peak_mib"],
            "worker_throttled_usec": after["cpu_throttled_usec"] - before["cpu_throttled_usec"],
        })
        expected = sum((len(part) + size - 1) // size for part in key_slices)
        if not result["errors"] and result["calls"] == expected:
            result.update({"verified_keys": total, "keys_per_s": total / result["elapsed_seconds"],
                           "worker_cpu_us_per_key": cpu / total})
        trials.append(result)
    return trials


SAME_NAME_DATASET = "items"
SAME_NAME_KEYS = [f"same-{i:04d}" for i in range(16)]
SAME_NAME_SCHEMA = {
    "fields": [
        {"path": ["owner"], "field_type": "String", "required": True, "nullable": False},
        {
            "path": ["rev"],
            "field_type": {"IntegerRange": {"min": 0, "max": 1000}},
            "required": True,
            "nullable": False,
        },
        {
            "path": ["meta", "note"],
            "field_type": {"StringBytes": {"min": 0, "max": 256}},
            "required": False,
            "nullable": True,
        },
    ],
}
SAME_NAME_SCOPES = {
    "doc-reader": ("read", {"document_collections": {SAME_NAME_DATASET: "read"}}),
    "sql-reader": ("read", {"sql_tables": {SAME_NAME_DATASET: "read"}}),
    "kv-writer": ("write", {"kv_prefixes": {SAME_NAME_KEYS[1]: "write"}}),
}


def same_doc(i, rev):
    return {
        "owner": f"user-{i % 4}",
        "rev": rev,
        "meta": {"note": f"doc-{i}-{rev}"},
        "tags": [i, True],
    }


def same_sql_row(i, rev):
    return [SAME_NAME_KEYS[i], rev, f"sql-{i}-{rev}"]


def canonical_same_value(kind, value):
    if kind == "kv":
        return None if value is None else value.hex()
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


class SameNameSuite:
    """Tracks ACKed state for KV, documents, and SQL sharing dataset and key names."""

    def __init__(self):
        self.models = {"kv": {}, "doc": {}, "sql": {}}
        self.unknown = {}
        self.outcomes = {"acknowledged": 0, "refused": 0, "unknown": 0}
        self.errors = {}
        self.mismatches = []

    def _note_error(self, error):
        name = type(error).__name__ + ":" + str(getattr(error, "code", ""))
        self.errors[name] = self.errors.get(name, 0) + 1
        return name

    def record_write(self, kind, key, new_val, call):
        try:
            call()
        except Exception as error:  # recorded, never retried
            self._note_error(error)
            code = getattr(error, "code", None)
            definite = (
                (type(error).__name__ == "ServerError" and code in base.DEFINITE)
                or type(error).__name__ == "ConnectError"
            )
            if definite:
                self.outcomes["refused"] += 1
            else:
                self.outcomes["unknown"] += 1
                slot = self.unknown.setdefault(
                    f"{kind}/{key}", [self.models[kind].get(key)]
                )
                slot.append(new_val)
            return False
        self.outcomes["acknowledged"] += 1
        self.models[kind][key] = new_val
        self.unknown.pop(f"{kind}/{key}", None)
        return True

    def _sql_mutate(self, client, statement, params, expected_rows):
        result = client.sql(statement, params)
        if result.get("rows") != expected_rows:
            self.mismatches.append(
                f"sql affected rows {result.get('rows')} != {expected_rows}"
            )

    def setup_and_churn(self, make_client):
        admin = make_client(timeout=20)
        began = time.monotonic()
        try:
            admin.document_create(SAME_NAME_DATASET, SAME_NAME_SCHEMA)
            admin.sql(
                f"CREATE TABLE {SAME_NAME_DATASET} ("
                "k VARCHAR(32) PRIMARY KEY, "
                "rev INTEGER NOT NULL, "
                "note VARCHAR(128) NOT NULL)"
            )
        except Exception as error:
            self._note_error(error)
            return {
                "seconds": round(time.monotonic() - began, 3),
                "setup_error": type(error).__name__ + ":" + str(getattr(error, "code", "")),
                "refusals": {},
            }

        for i, key in enumerate(SAME_NAME_KEYS):
            kv_val = f"kv-{i}-0".encode("utf-8")
            self.record_write("kv", key, kv_val, lambda k=key, v=kv_val: admin.kv_put(k, v))
            doc_val = same_doc(i, 0)
            self.record_write(
                "doc",
                key,
                doc_val,
                lambda k=key, v=doc_val: admin.document_insert(SAME_NAME_DATASET, k, v),
            )
            row = same_sql_row(i, 0)
            self.record_write(
                "sql",
                key,
                row,
                lambda r=row: self._sql_mutate(
                    admin, f"INSERT INTO {SAME_NAME_DATASET} VALUES (?,?,?)", r, 1
                ),
            )

        # Distinct updates/deletes/re-inserts across KV, documents, and SQL on identical keys.
        for i, key in enumerate(SAME_NAME_KEYS):
            if i % 2 == 0:
                kv_val = f"kv-{i}-10".encode("utf-8")
                self.record_write("kv", key, kv_val, lambda k=key, v=kv_val: admin.kv_put(k, v))
            if i % 5 == 0:
                self.record_write("kv", key, None, lambda k=key: admin.kv_delete(k))

            doc_val = same_doc(i, 20)
            self.record_write(
                "doc",
                key,
                doc_val,
                lambda k=key, v=doc_val: admin.document_replace(SAME_NAME_DATASET, k, v),
            )
            if i % 3 == 0:
                self.record_write(
                    "doc",
                    key,
                    None,
                    lambda k=key: admin.document_delete(SAME_NAME_DATASET, k),
                )
            if i == 0:
                reused_doc = same_doc(0, 99)
                self.record_write(
                    "doc",
                    key,
                    reused_doc,
                    lambda k=key, v=reused_doc: admin.document_insert(SAME_NAME_DATASET, k, v),
                )

            row = same_sql_row(i, 30)
            self.record_write(
                "sql",
                key,
                row,
                lambda k=key, r=row: self._sql_mutate(
                    admin,
                    f"UPDATE {SAME_NAME_DATASET} SET rev = ?, note = ? WHERE k = ?",
                    [r[1], r[2], k],
                    1,
                ),
            )
            if i % 4 == 0:
                self.record_write(
                    "sql",
                    key,
                    None,
                    lambda k=key: self._sql_mutate(
                        admin, f"DELETE FROM {SAME_NAME_DATASET} WHERE k = ?", [k], 1
                    ),
                )
            if i == 0:
                reused_row = same_sql_row(0, 199)
                self.record_write(
                    "sql",
                    key,
                    reused_row,
                    lambda r=reused_row: self._sql_mutate(
                        admin, f"INSERT INTO {SAME_NAME_DATASET} VALUES (?,?,?)", r, 1
                    ),
                )

        return {
            "seconds": round(time.monotonic() - began, 3),
            "refusals": self.check_refusals(admin),
        }

    def check_refusals(self, admin):
        live_key = SAME_NAME_KEYS[1]
        cases = {
            "create_index": (
                {"invalid_operation"},
                lambda: admin.sql(f"CREATE INDEX idx_items_rev ON {SAME_NAME_DATASET}(rev)"),
            ),
            "drop_table": (
                {"invalid_operation"},
                lambda: admin.sql(f"DROP TABLE {SAME_NAME_DATASET}"),
            ),
            "dml_through_sql_read": (
                {"invalid_operation"},
                lambda: admin.sql_read(f"DELETE FROM {SAME_NAME_DATASET}"),
            ),
            "schema_out_of_range": (
                {"invalid_operation"},
                lambda: admin.document_replace(
                    SAME_NAME_DATASET, live_key, {"owner": "u", "rev": 1001}
                ),
            ),
            "duplicate_insert": (
                {"invalid_operation", "conflict"},
                lambda: admin.document_insert(
                    SAME_NAME_DATASET, live_key, same_doc(1, 20)
                ),
            ),
            "duplicate_primary_key": (
                {"conflict", "invalid_operation"},
                lambda: admin.sql(
                    f"INSERT INTO {SAME_NAME_DATASET} VALUES (?,?,?)",
                    same_sql_row(1, 999),
                ),
            ),
        }
        out = {}
        for name, (expected_codes, call) in cases.items():
            try:
                call()
                code = "ACCEPTED"
            except Exception as error:
                code = getattr(error, "code", type(error).__name__)
            out[name] = {"code": code, "ok": code in expected_codes}
        return out

    def check_scoped(self, make_client, scoped_tokens):
        key = SAME_NAME_KEYS[1]
        doc_c = make_client(timeout=15, credential="doc-reader", token=scoped_tokens["doc-reader"])
        sql_c = make_client(timeout=15, credential="sql-reader", token=scoped_tokens["sql-reader"])
        kv_c = make_client(timeout=15, credential="kv-writer", token=scoped_tokens["kv-writer"])
        result = {}

        def allowed(name, kind, call):
            accept = self.unknown.get(f"{kind}/{key}", [self.models[kind].get(key)])
            try:
                actual = call()
            except Exception as error:
                result[name] = {
                    "code": getattr(error, "code", type(error).__name__),
                    "ok": False,
                }
            else:
                ok = canonical_same_value(kind, actual) in [
                    canonical_same_value(kind, v) for v in accept
                ]
                result[name] = {"code": "ACCEPTED", "ok": ok}

        def refused(name, call):
            try:
                call()
                code = "ACCEPTED"
            except Exception as error:
                code = getattr(error, "code", type(error).__name__)
            result[name] = {"code": code, "ok": code == "forbidden"}

        def sql_point_or_none(client):
            rows = client.sql_read(
                f"SELECT k, rev, note FROM {SAME_NAME_DATASET} WHERE k = ?", [key]
            )["rows"]
            return rows[0] if rows else None

        allowed("doc_reader_get", "doc", lambda: doc_c.document_get(SAME_NAME_DATASET, key))
        refused(
            "doc_reader_same_named_sql",
            lambda: doc_c.sql_read(f"SELECT k FROM {SAME_NAME_DATASET} WHERE k = ?", [key]),
        )
        refused("doc_reader_kv_get", lambda: doc_c.kv_get(key))

        allowed("sql_reader_query", "sql", lambda: sql_point_or_none(sql_c))
        refused(
            "sql_reader_same_named_doc",
            lambda: sql_c.document_get(SAME_NAME_DATASET, key),
        )
        refused("sql_reader_kv_get", lambda: sql_c.kv_get(key))

        allowed("kv_writer_get", "kv", lambda: kv_c.kv_get(key))
        refused(
            "kv_writer_same_named_doc",
            lambda: kv_c.document_get(SAME_NAME_DATASET, key),
        )
        refused(
            "kv_writer_same_named_sql",
            lambda: kv_c.sql_read(f"SELECT k FROM {SAME_NAME_DATASET} WHERE k = ?", [key]),
        )
        return result

    def verify(self, make_client):
        client = make_client(timeout=20)
        mismatches = list(self.mismatches)
        errors = {}
        began = time.monotonic()

        def read_checked(label, call):
            try:
                return True, call()
            except Exception as error:
                name = type(error).__name__ + ":" + str(getattr(error, "code", ""))
                errors[name] = errors.get(name, 0) + 1
                mismatches.append(f"{label}:{name}")
                return False, None

        for key in SAME_NAME_KEYS:
            ok, actual_kv = read_checked(f"kv/{key}", lambda k=key: client.kv_get(k))
            if ok:
                accept_kv = self.unknown.get(f"kv/{key}", [self.models["kv"].get(key)])
                if canonical_same_value("kv", actual_kv) not in [
                    canonical_same_value("kv", v) for v in accept_kv
                ]:
                    mismatches.append(f"kv/{key}")

            ok, actual_doc = read_checked(
                f"doc/{key}", lambda k=key: client.document_get(SAME_NAME_DATASET, k)
            )
            if ok:
                accept_doc = self.unknown.get(f"doc/{key}", [self.models["doc"].get(key)])
                if canonical_same_value("doc", actual_doc) not in [
                    canonical_same_value("doc", v) for v in accept_doc
                ]:
                    mismatches.append(f"doc/{key}")

            ok, rows = read_checked(
                f"sql/{key}",
                lambda k=key: client.sql_read(
                    f"SELECT k, rev, note FROM {SAME_NAME_DATASET} WHERE k = ?", [k]
                )["rows"],
            )
            if ok:
                accept_sql = self.unknown.get(f"sql/{key}", [self.models["sql"].get(key)])
                if canonical_same_value("sql", rows) not in [
                    canonical_same_value("sql", [] if v is None else [v])
                    for v in accept_sql
                ]:
                    mismatches.append(f"sql/{key}")

        sql_unknown = any(k.startswith("sql/") for k in self.unknown)
        if not sql_unknown:
            live_rows = sorted(
                (r for r in self.models["sql"].values() if r is not None),
                key=lambda r: r[0],
            )
            ok, count_rows = read_checked(
                "sql_count",
                lambda: client.sql_read(f"SELECT COUNT(*) FROM {SAME_NAME_DATASET}")["rows"],
            )
            if ok and count_rows != [[len(live_rows)]]:
                mismatches.append(f"sql_count:{count_rows}!={len(live_rows)}")

            ok, ordered_rows = read_checked(
                "sql_order",
                lambda: client.sql_read(
                    f"SELECT k, rev, note FROM {SAME_NAME_DATASET} ORDER BY k"
                )["rows"],
            )
            if ok and canonical_same_value("sql", ordered_rows) != canonical_same_value(
                "sql", live_rows
            ):
                mismatches.append("sql_order")

        return {
            "seconds": round(time.monotonic() - began, 3),
            "checked": len(SAME_NAME_KEYS) * 3,
            "mismatches": len(mismatches),
            "examples": mismatches[:10],
            "errors": errors,
        }


def wait_for_auto_idle(
    unit_name,
    cgroup_path,
    pid_before_idle,
    worker_config_path,
    timeout_seconds,
    poll_interval=0.1,
    proc_root=Path("/proc"),
):
    """Wait until route.py automatically stops the idle worker and cgroup/process vanish."""
    began = time.monotonic()
    deadline = began + timeout_seconds
    while True:
        props = systemctl_props(
            unit_name, "ActiveState", "SubState", "MainPID", "ExecMainStatus", "ControlGroup"
        )
        active_state = props.get("ActiveState", "")
        sub_state = props.get("SubState", "")
        main_pid = int(props.get("MainPID") or 0)
        exec_status = int(props.get("ExecMainStatus") or -1)
        cgroup_gone = not cgroup_path.exists()
        matching_pids = worker_pids_for_config(worker_config_path, proc_root=proc_root)
        pid_gone = not pid_exists(pid_before_idle, proc_root=proc_root)
        snapshot = {
            "timed_out": False,
            "stop_seconds": round(time.monotonic() - began, 3),
            "active_state": active_state,
            "sub_state": sub_state,
            "main_pid": main_pid,
            "stop_exit_status": exec_status,
            "control_group": props.get("ControlGroup", ""),
            "cgroup_gone": cgroup_gone,
            "pid_gone": pid_gone,
            "matching_pids": matching_pids,
        }
        if (
            active_state == "inactive"
            and sub_state == "dead"
            and main_pid == 0
            and cgroup_gone
            and pid_gone
            and not matching_pids
        ):
            return snapshot
        if time.monotonic() >= deadline:
            snapshot["timed_out"] = True
            return snapshot
        time.sleep(poll_interval)


IDLE_DENIALS = ("batch", "document", "sql", "status", "usage", "wake", "reclaim")


def probe_idle_denials(make_client, tokens, unit, group, worker_config, server_error):
    """Sample the inactive unit before and after each denied ingress request."""
    def sample():
        props = systemctl_props(unit, "ActiveState", "SubState", "MainPID",
                                "ExecMainStartTimestampMonotonic")
        return {
            "inactive": props.get("ActiveState") == "inactive" and props.get("SubState") == "dead",
            "main_pid": int(props.get("MainPID") or -1),
            "started_us": int(props.get("ExecMainStartTimestampMonotonic") or -1),
            "cgroup_gone": not group.exists(),
            "matching_pids": worker_pids_for_config(worker_config),
        }

    client = make_client(credential="kv-writer", token=tokens["kv-writer"])
    checks = {
        "batch": lambda: client.kv_get_many([SAME_NAME_KEYS[1], SAME_NAME_KEYS[0]]),
        "document": lambda: client.document_get(SAME_NAME_DATASET, SAME_NAME_KEYS[1]),
        "sql": lambda: client.sql_read(f"SELECT k FROM {SAME_NAME_DATASET}"),
        "status": client.project_status,
        "usage": client.project_usage,
        "wake": client.project_wake,
        "reclaim": lambda: client.request({"op": "economy_reclaim", "grant_bytes": 0}),
    }
    result = {"before": sample(), "checks": {}}
    for name, call in checks.items():
        try:
            call()
            outcome = "unexpected_success"
        except server_error as error:
            outcome = error.code
        result["checks"][name] = {"code": outcome, "after": sample()}
    return result


def idle_denials_passed(probe):
    if not isinstance(probe, dict):
        return False
    before = probe.get("before")
    checks = probe.get("checks")
    if not isinstance(before, dict) or not isinstance(checks, dict):
        return False
    start = before.get("started_us")
    return (
        type(start) is int and start >= 0
        and before == {"inactive": True, "main_pid": 0, "started_us": start,
                       "cgroup_gone": True, "matching_pids": []}
        and set(checks) == set(IDLE_DENIALS)
        and all(row == {"code": "forbidden", "after": before} for row in checks.values())
    )


def concurrent_auto_wake(
    make_client,
    clients,
    unit_name,
    cgroup_path,
    worker_config_path,
    pid_before_idle,
    invocation_before_idle="",
    proc_root=Path("/proc"),
):
    """Wake the stopped worker with concurrent independent project_status calls through ingress."""
    barrier = threading.Barrier(clients)
    stop_sampling = threading.Event()
    observed_pids = set()
    observed_lock = threading.Lock()

    def sample_workers():
        while not stop_sampling.is_set():
            pids = worker_pids_for_config(worker_config_path, proc_root=proc_root)
            if pids:
                with observed_lock:
                    observed_pids.update(pids)
            stop_sampling.wait(0.01)

    def probe_one(_idx):
        barrier.wait(timeout=30)
        started = time.perf_counter_ns()
        try:
            status = make_client(timeout=30).project_status()
            elapsed_ns = time.perf_counter_ns() - started
            storage = status.get("storage") if isinstance(status, dict) else None
            tag = "ok" if storage == "open" else f"storage:{storage}"
            return tag, elapsed_ns, status
        except Exception as error:
            elapsed_ns = time.perf_counter_ns() - started
            code = getattr(error, "code", "")
            if type(error).__name__ == "ServerError" and code == "busy":
                return "busy", elapsed_ns, None
            return f"{type(error).__name__}:{code}", elapsed_ns, None

    sampler = threading.Thread(target=sample_workers, daemon=True)
    sampler.start()
    began = time.monotonic()
    try:
        with ThreadPoolExecutor(max_workers=clients) as pool:
            results = list(pool.map(probe_one, range(clients)))
    finally:
        stop_sampling.set()
        sampler.join()
    wall_seconds = round(time.monotonic() - began, 3)

    props = systemctl_props(
        unit_name, "ActiveState", "SubState", "MainPID", "InvocationID", "ControlGroup"
    )
    pid_after_wake = int(props.get("MainPID") or 0)
    invocation_after_wake = props.get("InvocationID", "")
    active_state_after_wake = props.get("ActiveState", "")
    matching_pids_after_wake = worker_pids_for_config(worker_config_path, proc_root=proc_root)
    cg_prop = props.get("ControlGroup", "")
    actual_cgroup = (
        Path("/sys/fs/cgroup") / cg_prop.lstrip("/") if cg_prop else cgroup_path
    )
    cgroup_pids_after_wake = read_cgroup_pids(actual_cgroup)

    latencies_ns = [elapsed_ns for _, elapsed_ns, _ in results]
    ok_count = sum(1 for tag, _, _ in results if tag == "ok")
    busy_count = sum(1 for tag, _, _ in results if tag == "busy")
    errors = {}
    wake_status = None
    for tag, _, status in results:
        if tag == "ok" and wake_status is None:
            wake_status = status
        elif tag not in ("ok", "busy"):
            errors[tag] = errors.get(tag, 0) + 1

    exactly_one_new_worker = (
        active_state_after_wake == "active"
        and pid_after_wake > 0
        and pid_after_wake != pid_before_idle
        and (not invocation_before_idle or invocation_after_wake != invocation_before_idle)
        and matching_pids_after_wake == [pid_after_wake]
        and cgroup_pids_after_wake == [pid_after_wake]
        and len(observed_pids) <= 1
        and (not observed_pids or observed_pids == {pid_after_wake})
    )

    return {
        "clients": clients,
        "seconds": wall_seconds,
        "timings_ms": {
            "min": base.percentile(latencies_ns, 0.0),
            "p50": base.percentile(latencies_ns, 0.5),
            "p99": base.percentile(latencies_ns, 0.99),
            "max": base.percentile(latencies_ns, 1.0),
        },
        "ok": ok_count,
        "busy": busy_count,
        "errors": errors,
        "pid_before_idle": pid_before_idle,
        "pid_after_wake": pid_after_wake,
        "invocation_before_idle": invocation_before_idle,
        "invocation_after_wake": invocation_after_wake,
        "active_state_after_wake": active_state_after_wake,
        "matching_pids_after_wake": matching_pids_after_wake,
        "cgroup_pids_after_wake": cgroup_pids_after_wake,
        "observed_worker_pids_during_wake": sorted(observed_pids),
        "exactly_one_new_worker": exactly_one_new_worker,
        "wake_status": wake_status,
    }


def check_worker(snapshot, pid):
    """Require evidence from the intended systemd worker, including after wake."""
    if not isinstance(snapshot, dict) or not snapshot or "missing" in snapshot:
        return "cgroup_missing"
    if type(pid) is not int or pid <= 0 or snapshot.get("pid") != pid:
        return "cgroup_pid"
    expected = {"max_bytes": str(64 << 20), "swap_max": "0", "high_bytes": str(60 << 20),
                "tasks_max": "48", "nofile": ["512", "512"], "cpu_max": "100000 100000"}
    if any(snapshot.get(key) != value for key, value in expected.items()):
        return "worker_limits"
    if any(type(snapshot.get(k)) is not int or snapshot[k] < 0 for k in ("oom", "oom_kill")):
        return "cgroup_events"
    if snapshot["oom"] or snapshot["oom_kill"]:
        return "cgroup_oom"
    peak = snapshot.get("peak_mib")
    if type(peak) not in (int, float) or not 0 < peak <= 64:
        return "cgroup_peak"
    return None


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--sdk", required=True, type=Path)
    parser.add_argument("--deploy", required=True, type=Path)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--keys", type=int, default=300_000)
    parser.add_argument("--clients", type=int, default=16)
    parser.add_argument("--quota", type=int, default=268_435_456)
    parser.add_argument("--sessions", action="store_true", help="Use bounded client TLS sessions for bulk KV phases only")
    parser.add_argument("--worker-identity", choices=WORKER_IDENTITIES, default="rsa2048",
                        help="ephemeral worker leaf only, ingress keeps RSA-2048")
    parser.add_argument("--compare-reads", type=int, choices=range(2, 65), metavar="2..64",
                        help="compare session GET and kv_get_many in four full passes after verification")
    parser.add_argument("--grant", type=int, default=0)
    parser.add_argument(
        "--auto-idle-seconds",
        type=int,
        default=None,
        help=(
            "Wait for router idle stop after this many seconds instead of manual systemctl stop, "
            "and run economy_sql + economy_documents same-name checks through ingress."
        ),
    )
    args = parser.parse_args(argv)

    if args.clients < 1:
        parser.error("--clients must be >= 1")
    if args.keys < args.clients:
        parser.error("--keys must be >= --clients")
    if args.quota < (1 << 20):
        parser.error("--quota must be >= 1 MiB")
    if args.grant < 0:
        parser.error("--grant must be >= 0")
    if args.auto_idle_seconds is not None and not 1 <= args.auto_idle_seconds <= 86400:
        parser.error("--auto-idle-seconds must be between 1 and 86400")
    return args


def evaluate_failures(report, write_outcomes, auto_mode=False):
    failures = []
    for phase_name in ("verify", "verify_after_rewrite"):
        if phase_name in report and report[phase_name].get("calls") != report["keys"]:
            failures.append(f"{phase_name}_incomplete")
    if report["verify"]["mismatches"] or report["verify"]["errors"]:
        failures.append("verify_mismatch_or_error")
    if "verify_after_rewrite" in report and (
        report["verify_after_rewrite"]["mismatches"]
        or report["verify_after_rewrite"]["errors"]
    ):
        failures.append("verify_after_rewrite_mismatch_or_error")
    if (
        write_outcomes["unknown"] > 0
        or report["verify"]["unknown_keys"] > 0
        or report.get("verify_after_rewrite", {}).get("unknown_keys", 0) > 0
    ):
        failures.append("unknown_outcome")

    cg_key = "cgroup_before_idle" if auto_mode else "cgroup_before_stop"
    if auto_mode:
        before = report["auto_idle"]["pid_before_idle"]
        after = report["auto_wake"]["pid_after_wake"]
    else:
        before = report["restart"]["pid_before_stop"]
        after = report["restart"]["pid_after_wake"]
    if "compare_reads" in report:
        width = report["compare_reads"]
        trials = report.get("read_trials", [])
        parts = partition_keys(report["keys"], report["clients"])
        if ([trial.get("max_keys_per_request") for trial in trials] != [1, width, width, 1]
                or any(t.get("errors") != {} or t.get("verified_keys") != report["keys"]
                       or t.get("worker_pid") != after
                       or t.get("calls") != sum((len(p) + size - 1) // size for p in parts)
                       for t, size in zip(trials, (1, width, width, 1)))):
            failures.append("read_comparison_failed")
    for phase, snapshot, pid in (
        ("reclaim", report["reclaim"].get("cgroup_after"), before),
        (cg_key, report.get(cg_key), before),
        ("cgroup_after_verify", report.get("cgroup_after_verify"), after),
    ):
        issue = check_worker(snapshot, pid)
        if issue:
            failures.append(f"{phase}:{issue}")

    reclaim_result = report["reclaim"]["result"]
    if (
        not isinstance(reclaim_result, dict)
        or "error" in reclaim_result
        or "new_bytes" not in reclaim_result
    ):
        failures.append("reclaim_failed")

    if not auto_mode:
        restart = report["restart"]
        if restart["stop_exit_status"] != 0:
            failures.append(f"stop_exit_status:{restart['stop_exit_status']}")
        wake_status = restart["wake_status"]
        if (
            not isinstance(wake_status, dict)
            or wake_status.get("storage") != "open"
            or restart["pid_after_wake"] <= 0
            or restart["pid_after_wake"] == restart["pid_before_stop"]
        ):
            failures.append("restart_wake_failed")
        return failures

    auto_idle = report["auto_idle"]
    if auto_idle.get("pid_before_idle", 0) <= 0:
        failures.append("idle_missing_initial_pid")
    if auto_idle["timed_out"]:
        failures.append("idle_stop_timeout")
    if auto_idle["stop_exit_status"] != 0:
        failures.append(f"stop_exit_status:{auto_idle['stop_exit_status']}")
    if not auto_idle["cgroup_gone"]:
        failures.append("idle_cgroup_not_gone")
    if not auto_idle["pid_gone"] or auto_idle["matching_pids"]:
        failures.append("idle_process_not_gone")

    if not idle_denials_passed(report.get("idle_denials")):
        failures.append("idle_denials_unverified")

    auto_wake = report["auto_wake"]
    if auto_wake["ok"] + auto_wake["busy"] != report["clients"]:
        failures.append("auto_wake_incomplete")
    if auto_wake["ok"] < 1:
        failures.append("auto_wake_no_ok")
    if auto_wake["errors"]:
        failures.append("auto_wake_errors")
    if not auto_wake["exactly_one_new_worker"]:
        failures.append("auto_wake_worker_count")

    same_name = report["same_name"]
    if same_name["outcomes"]["unknown"] > 0:
        failures.append("same_name_unknown_outcome")
    if same_name["errors"]:
        failures.append("same_name_client_errors")
    if same_name.get("setup", {}).get("setup_error"):
        failures.append("same_name_setup_failed")
    refusals = same_name.get("setup", {}).get("refusals", {})
    if set(refusals) != {"create_index", "drop_table", "dml_through_sql_read",
                        "schema_out_of_range", "duplicate_insert", "duplicate_primary_key"}:
        failures.append("same_name_incomplete_refusals")
    for name, check in refusals.items():
        if not check.get("ok"):
            failures.append(f"same_name_refusal:{name}")
    for group in ("scoped_before_reclaim", "scoped_after_wake"):
        checks = same_name.get(group, {})
        if set(checks) != {"doc_reader_get", "doc_reader_same_named_sql", "doc_reader_kv_get",
                          "sql_reader_query", "sql_reader_same_named_doc", "sql_reader_kv_get",
                          "kv_writer_get", "kv_writer_same_named_doc", "kv_writer_same_named_sql"}:
            failures.append(f"same_name_{group}_incomplete")
        for name, check in checks.items():
            if not check.get("ok"):
                failures.append(f"same_name_{group}:{name}")
    for verify_key in ("verify_before_reclaim", "verify_after_reclaim", "verify_after_wake"):
        part = same_name.get(verify_key, {})
        if (part.get("checked") != 3 * len(SAME_NAME_KEYS)
                or part.get("mismatches") != 0 or part.get("errors") != {}):
            failures.append(f"same_name_{verify_key}_failed")
    if report.get("sql_store_file_created"):
        failures.append("separate_sql_store_created")
    return failures


def main():
    args = parse_args()
    auto_mode = args.auto_idle_seconds is not None

    binary_src = args.binary.resolve()
    sdk_dir = args.sdk.resolve()
    deploy_dir = args.deploy.resolve()
    root = args.root.resolve()

    if not binary_src.is_file():
        raise SystemExit(f"emda-server binary not found: {binary_src}")
    if root.exists() and any(root.iterdir()):
        raise SystemExit("fixture root must be new and empty")

    sys.path.insert(0, str(sdk_dir))
    from emda_db import Client, ServerError

    if not (deploy_dir / "route.py").is_file():
        raise SystemExit(f"Harbor router not found: {deploy_dir / 'route.py'}")

    nobody_uid = pwd.getpwnam("nobody").pw_uid
    nogroup_gid = grp.getgrnam("nogroup").gr_gid

    # Root must be traversable by nobody so the systemd worker can exec the
    # binary and access worker.json, its key, and its private data_root.
    root.mkdir(mode=0o755, parents=True, exist_ok=True)
    os.chmod(root, 0o755)

    server_bin = root / "emda-server"
    shutil.copy2(binary_src, server_bin)
    os.chmod(server_bin, 0o755)
    binary_sha256 = hashlib.sha256(server_bin.read_bytes()).hexdigest()

    project_id = f"atlas-{secrets.token_hex(4)}"
    unit_name = f"emda-server-economy@{project_id}.service"
    unit_path = Path(f"/run/systemd/system/{unit_name}")
    if unit_path.exists():
        raise SystemExit(f"refusing to overwrite existing systemd unit: {unit_path}")
    cgroup_path = unit_cgroup_dir(unit_name)

    worker_port = free_port()
    clients = args.clients
    total_keys = args.keys

    route_max_connections = min(64, max(32, clients * 2))
    ingress_max_connections = min(128, max(32, clients * 2 + 8))
    worker_max_connections = min(128, max(32, clients * 2 + 8))
    project_max_in_flight = min(route_max_connections, clients + 4)

    owner_token = secrets.token_hex(32)
    probe_token = secrets.token_hex(32)
    credentials = [
        {
            "id": "owner",
            "role": "admin",
            "expires_unix_seconds": 4102444800,
            "token_sha256": token_sha256(owner_token),
        },
        {
            "id": "probe",
            "role": "admin",
            "expires_unix_seconds": 4102444800,
            "token_sha256": token_sha256(probe_token),
        },
    ]
    scoped_tokens = {}
    if auto_mode:
        for scope_id, (role, scope) in SAME_NAME_SCOPES.items():
            tok = secrets.token_hex(32)
            scoped_tokens[scope_id] = tok
            credentials.append({
                "id": scope_id,
                "role": role,
                "expires_unix_seconds": 4102444800,
                "token_sha256": token_sha256(tok),
                "scope": scope,
            })

    # Worker TLS cert/key and private data_root with a dedicated ext4 loop volume.
    worker_cert = root / "worker-cert.pem"
    worker_key = root / "worker-key.pem"
    generate_cert(worker_cert, worker_key, args.worker_identity)
    os.chmod(worker_cert, 0o644)
    os.chown(worker_key, nobody_uid, nogroup_gid)
    os.chmod(worker_key, 0o600)

    worker_data = root / "worker"
    worker_data.mkdir(mode=0o700)
    os.chown(worker_data, nobody_uid, nogroup_gid)
    os.chmod(worker_data, 0o700)

    mib = 1 << 20
    volume_bytes = ((2 * args.quota + mib - 1) // mib) * mib
    volume_image = root / "volume.ext4"
    with volume_image.open("wb") as handle:
        os.ftruncate(handle.fileno(), volume_bytes)
    project_dir = worker_data / project_id
    project_dir.mkdir(mode=0o700)

    worker_project = {
        "id": project_id,
        "max_in_flight": project_max_in_flight,
        "data_log_bytes": 8 << 20,
        "sql_log_bytes": 1 << 20,
        "max_live_keys_per_store": 16384,
        "max_volume_bytes": volume_bytes,
        "economy_data_bytes": args.quota,
        "credentials": credentials,
    }
    if auto_mode:
        worker_project["economy_documents"] = True
        worker_project["economy_sql"] = True
    if args.grant > 0:
        worker_project["economy_reclaim_max_grant_bytes"] = args.grant

    worker_config = {
        "bind": f"127.0.0.1:{worker_port}",
        "data_root": str(worker_data),
        "tls_cert": str(worker_cert),
        "tls_key": str(worker_key),
        "max_connections": worker_max_connections,
        "timeout_ms": 15000,
        "projects": [worker_project],
    }
    worker_config_path = root / "worker.json"
    write_private(
        worker_config_path,
        json.dumps(worker_config, indent=2) + "\n",
        uid=nobody_uid,
        gid=nogroup_gid,
    )

    # Root-private router socket/lock directories and ingress/router config directory.
    router_dir = base.private_dir(root / "router")
    socket_path = router_dir / f"{project_id}.sock"
    lock_dir = base.private_dir(root / "locks")

    ingress_dir = base.private_dir(root / "ingress")
    ingress_cert = ingress_dir / "ingress-cert.pem"
    ingress_key = ingress_dir / "ingress-key.pem"
    generate_cert(ingress_cert, ingress_key)
    os.chmod(ingress_cert, 0o644)
    os.chmod(ingress_key, 0o600)

    probe_token_path = ingress_dir / "probe.token"
    write_private(probe_token_path, probe_token + "\n")

    credentials_path = ingress_dir / "credentials.json"
    write_private(
        credentials_path,
        json.dumps({"projects": [{"id": project_id, "credentials": credentials}]}, indent=2) + "\n",
    )

    systemd_config_path = ingress_dir / "project.json"
    write_private(
        systemd_config_path,
        json.dumps({
            "project": project_id,
            "max_volume_bytes": volume_bytes,
            "timeout_seconds": 30,
            "economy": True,
        }, indent=2) + "\n",
    )

    route_config_path = ingress_dir / "route.json"
    write_private(
        route_config_path,
        json.dumps({
            "preferred_worker": "local",
            "port": worker_port,
            "idle_seconds": args.auto_idle_seconds if auto_mode else 3600,
            "ready_timeout_seconds": 30,
            "max_connections": route_max_connections,
            "connection_seconds": 60,
            "server_name": "localhost",
            "ca_file": str(worker_cert),
            "probe_token_file": str(probe_token_path),
            "probe_credential": "probe",
        }, indent=2) + "\n",
    )

    ingress_config_path = ingress_dir / "ingress.json"
    write_private(
        ingress_config_path,
        json.dumps({
            "bind": "127.0.0.1:0",
            "tls_cert": str(ingress_cert),
            "tls_key": str(ingress_key),
            "max_connections": ingress_max_connections,
            "timeout_ms": 45000,
            "credentials_file": str(credentials_path),
            "credentials_poll_ms": 1000,
            "projects": [{
                "id": project_id,
                "socket": str(socket_path),
                "max_in_flight": project_max_in_flight,
                "server_name": "localhost",
                "ca_file": str(worker_cert),
            }],
        }, indent=2) + "\n",
    )

    unit_text = "\n".join([
        "[Unit]",
        f"Description=EMDA-DB economy Harbor acceptance worker ({project_id})",
        "After=network.target",
        "",
        "[Service]",
        "Type=notify",
        "NotifyAccess=main",
        "User=nobody",
        "Group=nogroup",
        "UMask=0077",
        "Environment=MALLOC_ARENA_MAX=2",
        f"ExecStart={server_bin} --single-project {worker_config_path}",
        "TimeoutStopSec=90s",
        "CPUQuota=100%",
        "TasksMax=48",
        "LimitNOFILE=512",
        "MemoryHigh=60M",
        "MemoryMax=64M",
        "MemorySwapMax=0",
        "",
    ])

    def handle_term(signum, _frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, handle_term)

    volume_mounted = False
    unit_installed = False
    router_proc = None
    router_logs = ()
    ingress_proc = None
    ingress_logs = ()
    failures = []

    report = {
        "label": (
            "economy Harbor acceptance (auto-idle + SQL/documents)"
            if auto_mode
            else "economy KV Harbor acceptance"
        ),
        "project_id": project_id,
        "unit": unit_name,
        "clients": clients,
        "keys": total_keys,
        "quota": args.quota,
        "volume_bytes": volume_bytes,
        "grant": args.grant,
        "kv_sessions": args.sessions,
        "worker_identity": args.worker_identity,
        "ingress_identity": "rsa2048",
        "binary_sha256": binary_sha256,
    }
    if auto_mode:
        report["auto_idle_seconds"] = args.auto_idle_seconds

    try:
        subprocess.run(
            ["mkfs.ext4", "-q", "-F", str(volume_image)],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        subprocess.run(
            ["mount", "-o", "loop", str(volume_image), str(project_dir)],
            check=True,
        )
        volume_mounted = True
        try:
            (project_dir / "lost+found").rmdir()
        except OSError:
            pass
        os.chown(project_dir, nobody_uid, nogroup_gid)
        os.chmod(project_dir, 0o700)

        with unit_path.open("x", encoding="utf-8") as unit:
            unit_installed = True
            unit.write(unit_text)
        os.chmod(unit_path, 0o644)
        systemctl("daemon-reload")

        router_proc, router_logs = start_router(
            deploy_dir,
            sdk_dir,
            systemd_config_path,
            route_config_path,
            socket_path,
            lock_dir,
            root / "router.stdout.log",
            root / "router.stderr.log",
        )

        ingress_proc, ingress_port, ingress_logs = start_ingress(
            server_bin,
            ingress_config_path,
            root / "ingress.stdout.log",
            root / "ingress.stderr.log",
        )

        def make_client(timeout=15, credential="owner", token=owner_token):
            return Client(
                host="127.0.0.1",
                port=ingress_port,
                server_name="localhost",
                project=project_id,
                credential=credential,
                token=token,
                ca_file=str(ingress_cert),
                timeout=timeout,
            )

        same_name = SameNameSuite() if auto_mode else None
        same_name_setup = None
        same_name_scoped_before = None
        same_name_verify_before = None
        if auto_mode:
            same_name_setup = same_name.setup_and_churn(make_client)
            same_name_scoped_before = same_name.check_scoped(make_client, scoped_tokens)
            same_name_verify_before = same_name.verify(make_client)

        key_slices = partition_keys(total_keys, clients)
        failed = set()

        def grow_op(i):
            return base.value(i, 0), lambda s: s.kv_put(f"{i:010x}", base.value(i, 0))

        def churn_op(i):
            if base.deleted(i, 1):
                return None, lambda s: s.kv_delete(f"{i:010x}")
            return base.value(i, 1), lambda s: s.kv_put(f"{i:010x}", base.value(i, 1))

        report["grow"] = phase(make_client, key_slices, base.acked(grow_op), cgroup_path, failed, sessions=args.sessions)
        churn = base.acked(churn_op)
        report["churn"] = phase(make_client, key_slices, churn, cgroup_path, failed, sessions=args.sessions)
        report["refused_keys_before_reclaim"] = len(failed)

        if not auto_mode:
            # Not part of the timed phases: SQL is refused for economy data.
            try:
                make_client().sql("SELECT 1")
                report["sql_refused"] = False
            except Exception as error:
                report["sql_refused"] = type(error).__name__ + ":" + str(getattr(error, "code", ""))

        report["usage_before_reclaim"] = base.safe(
            lambda: make_client().project_usage().get("economy_data"),
        )

        # Admin reclaim through the ingress with a disk-peak sampler over the project dir.
        stop_sampling = threading.Event()
        peak = {"bytes": 0, "entries": set()}
        disk_sampler = threading.Thread(
            target=sample_disk_peak,
            args=(project_dir, stop_sampling, peak),
            daemon=True,
        )
        disk_sampler.start()
        reclaim_began = time.monotonic()
        try:
            reclaim_result = make_client(timeout=50).request({
                "op": "economy_reclaim",
                "grant_bytes": args.grant,
            })
        except Exception as error:  # recorded, never retried
            reclaim_result = {"error": type(error).__name__ + ":" + str(getattr(error, "code", ""))}
        stop_sampling.set()
        disk_sampler.join()
        report["reclaim"] = {
            "seconds": round(time.monotonic() - reclaim_began, 2),
            "result": reclaim_result,
            "disk_peak_bytes": peak["bytes"],
            "entries_seen": sorted(peak["entries"]),
            "usage_after": base.safe(lambda: make_client().project_usage().get("economy_data")),
            "cgroup_after": cgroup_snapshot(cgroup_path),
        }

        if auto_mode:
            same_name_verify_after_reclaim = same_name.verify(make_client)
            report["cgroup_before_idle"] = cgroup_snapshot(cgroup_path)
            idle_props = systemctl_props(unit_name, "MainPID", "InvocationID", "ControlGroup")
            pid_before_idle = int(idle_props.get("MainPID") or 0)
            invocation_before_idle = idle_props.get("InvocationID", "")
            cg_before = idle_props.get("ControlGroup", "")
            effective_cgroup = (
                Path("/sys/fs/cgroup") / cg_before.lstrip("/") if cg_before else cgroup_path
            )
            idle_state = wait_for_auto_idle(
                unit_name,
                effective_cgroup,
                pid_before_idle,
                worker_config_path,
                timeout_seconds=args.auto_idle_seconds + 45,
            )
            report["auto_idle"] = {
                "idle_seconds": args.auto_idle_seconds,
                "pid_before_idle": pid_before_idle,
                "invocation_before_idle": invocation_before_idle,
                **idle_state,
            }
            report["idle_denials"] = probe_idle_denials(
                make_client, scoped_tokens, unit_name, effective_cgroup, worker_config_path, ServerError
            )
            report["auto_wake"] = concurrent_auto_wake(
                make_client,
                clients,
                unit_name,
                cgroup_path,
                worker_config_path,
                pid_before_idle,
                invocation_before_idle=invocation_before_idle,
            )
        else:
            report["cgroup_before_stop"] = cgroup_snapshot(cgroup_path)
            pid_before_stop = int(systemctl_prop(unit_name, "MainPID") or 0)
            systemctl("stop", unit_name, timeout=120)
            stop_exit_status = int(systemctl_prop(unit_name, "ExecMainStatus") or -1)

            # Let the router wake the stopped worker on the next request through ingress.
            # Because the unit was stopped out-of-band, the first connection can hit
            # the router's cached endpoint, invalidate it (returning unavailable), and
            # the following request triggers SystemdProject.operate("ensure", "local").
            wake_began = time.monotonic()
            stale_route_invalidated = False
            wake_attempts = 0
            wake_status = None
            try:
                wake_attempts += 1
                wake_status = make_client().project_status()
            except ServerError as error:
                if error.code != "unavailable":
                    wake_status = {"error": f"{type(error).__name__}:{error.code}"}
                else:
                    stale_route_invalidated = True
                    try:
                        wake_attempts += 1
                        wake_status = make_client().project_status()
                    except Exception as retry_error:
                        wake_status = {
                            "error": type(retry_error).__name__ + ":" + str(getattr(retry_error, "code", "")),
                        }
            except Exception as error:
                wake_status = {"error": type(error).__name__ + ":" + str(getattr(error, "code", ""))}
            pid_after_wake = int(systemctl_prop(unit_name, "MainPID") or 0)
            report["restart"] = {
                "pid_before_stop": pid_before_stop,
                "stop_exit_status": stop_exit_status,
                "wake_seconds": round(time.monotonic() - wake_began, 2),
                "wake_attempts": wake_attempts,
                "stale_route_invalidated": stale_route_invalidated,
                "pid_after_wake": pid_after_wake,
                "wake_status": wake_status,
            }

        report["verify"] = run_verify(make_client, key_slices, total_keys, cgroup_path, sessions=args.sessions)
        if auto_mode:
            same_name_verify_after_wake = same_name.verify(make_client)
            same_name_scoped_after = same_name.check_scoped(make_client, scoped_tokens)
            report["sql_store_file_created"] = (project_dir / "sql" / "records.log").exists()
            report["same_name"] = {
                "dataset": SAME_NAME_DATASET,
                "keys": len(SAME_NAME_KEYS),
                "setup": same_name_setup,
                "scoped_before_reclaim": same_name_scoped_before,
                "verify_before_reclaim": same_name_verify_before,
                "verify_after_reclaim": same_name_verify_after_reclaim,
                "verify_after_wake": same_name_verify_after_wake,
                "scoped_after_wake": same_name_scoped_after,
                "outcomes": dict(same_name.outcomes),
                "errors": dict(same_name.errors),
            }

        refused = sorted(failed)
        if refused:
            failed_again = set()
            rewrite_clients = min(clients, len(refused))
            rewrite_slices = [refused[w::rewrite_clients] for w in range(rewrite_clients)]
            report["rewrite"] = phase(
                make_client, rewrite_slices, churn, cgroup_path, failed_again, sessions=args.sessions,
            )
            report["rewrite"]["keys"] = len(refused)
            report["rewrite"]["refused_again"] = len(failed_again)
            report["verify_after_rewrite"] = run_verify(
                make_client, key_slices, total_keys, cgroup_path, sessions=args.sessions,
            )

        if args.compare_reads is not None:
            report["compare_reads"] = args.compare_reads
            if not base.UNKNOWN:
                report["read_trials"] = compare_reads(make_client, key_slices, cgroup_path, args.compare_reads)
        report["usage_after_verify"] = base.safe(
            lambda: make_client().project_usage().get("economy_data"),
        )
        report["cgroup_after_verify"] = cgroup_snapshot(cgroup_path)
        report["write_outcomes"] = dict(base.OUTCOMES)

        stats, notes = journal_diagnostics(unit_name)
        if stats:
            report["economy_stats"] = stats
        if notes:
            report["server_reclaim_notes"] = notes

        failures = evaluate_failures(report, base.OUTCOMES, auto_mode=auto_mode)
        report["failures"] = failures
        print(json.dumps(report, indent=1))
    finally:
        stop_process(ingress_proc, ingress_logs)
        stop_process(router_proc, router_logs)
        socket_path.unlink(missing_ok=True)
        if unit_installed:
            systemctl("stop", unit_name, timeout=120, check=False)
            unit_path.unlink(missing_ok=True)
            systemctl("daemon-reload", timeout=60, check=False)
        if volume_mounted:
            umount = subprocess.run(
                ["umount", str(project_dir)],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if umount.returncode != 0:
                print(
                    f"warning: failed to unmount {project_dir}: {umount.stderr.strip()}",
                    file=sys.stderr,
                )

    if failures:
        sys.exit(1)


if __name__ == "__main__":
    main()
