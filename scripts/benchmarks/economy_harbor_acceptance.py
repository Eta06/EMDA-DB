"""KV acceptance for the EMDA-DB economy profile through the real Harbor chain.

Runs as root on a Linux host with systemd, cgroup v2 and OpenSSL. Traffic
flows through the full Harbor entry path:

  client TLS -> emda-server harbor-ingress -> deploy/harbor/route.py (Unix
  socket) -> systemd unit emda-server-economy@<id>.service (emda-server
  --single-project, 64 MiB MemoryMax, swap disabled, running as nobody)

Phases: grow (distinct keys), churn (updates and deletes), operator reclaim
with a disk-peak sampler, graceful worker stop via systemctl followed by
router-driven wake on the next request, exact verification of every key
against the per-key acknowledgement model, and (if any writes were refused
before reclaim) rewriting those refused keys and verifying again.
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


def generate_cert(cert_path, key_path):
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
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
    snapshot = {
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


def drive(make_client, indices, action):
    # harbor-ingress serves one authenticated request per TLS connection without
    # negotiating the emda-session-v1 ALPN, so clients call operations directly.
    began = time.monotonic()
    latencies, errors, slow, failed = [], {}, [], []
    client = make_client()
    for i in indices:
        start = time.perf_counter_ns()
        try:
            if action(client, i) is base.SKIP:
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
    return latencies, errors, slow, time.monotonic() - began, failed


def phase(make_client, worker_slices, action, cgroup_path, failed_out=None):
    sampler = AnonSampler(cgroup_path)
    begin = time.monotonic()
    with ThreadPoolExecutor(len(worker_slices)) as pool:
        results = list(pool.map(lambda indices: drive(make_client, indices, action), worker_slices))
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


def run_verify(make_client, key_slices, total_keys, cgroup_path):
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

    result = phase(make_client, key_slices, verify_op, cgroup_path)
    result["mismatches"] = len(mismatches)
    result["unknown_keys"] = len(unknown_seen)
    result["not_intended_final"] = sum(
        1 for i in range(total_keys)
        if base.MODEL.get(i) != (None if base.deleted(i, 1) else base.value(i, 1))
    )
    return result


def has_oom(snapshot):
    if not isinstance(snapshot, dict):
        return False
    return snapshot.get("oom", 0) > 0 or snapshot.get("oom_kill", 0) > 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--sdk", required=True, type=Path)
    parser.add_argument("--deploy", required=True, type=Path)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--keys", type=int, default=300_000)
    parser.add_argument("--clients", type=int, default=16)
    parser.add_argument("--quota", type=int, default=268_435_456)
    parser.add_argument("--grant", type=int, default=0)
    args = parser.parse_args()

    if args.clients < 1:
        parser.error("--clients must be >= 1")
    if args.keys < args.clients:
        parser.error("--keys must be >= --clients")
    if args.quota < (1 << 20):
        parser.error("--quota must be >= 1 MiB")
    if args.grant < 0:
        parser.error("--grant must be >= 0")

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
    cgroup_path = unit_cgroup_dir(unit_name)

    worker_port = free_port()
    clients = args.clients
    keys_per_client = args.keys // clients
    total_keys = keys_per_client * clients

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

    # Worker TLS cert/key and private data_root with a dedicated ext4 loop volume.
    worker_cert = root / "worker-cert.pem"
    worker_key = root / "worker-key.pem"
    generate_cert(worker_cert, worker_key)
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
            "idle_seconds": 3600,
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
        "label": "economy KV Harbor acceptance",
        "project_id": project_id,
        "unit": unit_name,
        "clients": clients,
        "keys": total_keys,
        "quota": args.quota,
        "volume_bytes": volume_bytes,
        "grant": args.grant,
        "binary_sha256": binary_sha256,
    }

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

        unit_installed = True
        unit_path.write_text(unit_text, encoding="utf-8")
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

        def make_client(timeout=15):
            return Client(
                host="127.0.0.1",
                port=ingress_port,
                server_name="localhost",
                project=project_id,
                credential="owner",
                token=owner_token,
                ca_file=str(ingress_cert),
                timeout=timeout,
            )

        key_slices = [
            range(w * keys_per_client, (w + 1) * keys_per_client)
            for w in range(clients)
        ]
        failed = set()

        def grow_op(i):
            return base.value(i, 0), lambda s: s.kv_put(f"{i:010x}", base.value(i, 0))

        def churn_op(i):
            if base.deleted(i, 1):
                return None, lambda s: s.kv_delete(f"{i:010x}")
            return base.value(i, 1), lambda s: s.kv_put(f"{i:010x}", base.value(i, 1))

        report["grow"] = phase(make_client, key_slices, base.acked(grow_op), cgroup_path, failed)
        churn = base.acked(churn_op)
        report["churn"] = phase(make_client, key_slices, churn, cgroup_path, failed)
        report["refused_keys_before_reclaim"] = len(failed)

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

        report["verify"] = run_verify(make_client, key_slices, total_keys, cgroup_path)

        refused = sorted(failed)
        if refused:
            failed_again = set()
            rewrite_clients = min(clients, len(refused))
            rewrite_slices = [refused[w::rewrite_clients] for w in range(rewrite_clients)]
            report["rewrite"] = phase(
                make_client, rewrite_slices, churn, cgroup_path, failed_again,
            )
            report["rewrite"]["keys"] = len(refused)
            report["rewrite"]["refused_again"] = len(failed_again)
            report["verify_after_rewrite"] = run_verify(
                make_client, key_slices, total_keys, cgroup_path,
            )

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

        if report["verify"]["mismatches"] or report["verify"]["errors"]:
            failures.append("verify_mismatch_or_error")
        if "verify_after_rewrite" in report and (
            report["verify_after_rewrite"]["mismatches"]
            or report["verify_after_rewrite"]["errors"]
        ):
            failures.append("verify_after_rewrite_mismatch_or_error")
        if (
            base.OUTCOMES["unknown"] > 0
            or report["verify"]["unknown_keys"] > 0
            or report.get("verify_after_rewrite", {}).get("unknown_keys", 0) > 0
        ):
            failures.append("unknown_outcome")
        if any(has_oom(cg) for cg in (
            report["reclaim"]["cgroup_after"],
            report["cgroup_before_stop"],
            report["cgroup_after_verify"],
        )):
            failures.append("cgroup_oom")
        if not isinstance(reclaim_result, dict) or "error" in reclaim_result or "new_bytes" not in reclaim_result:
            failures.append("reclaim_failed")
        if stop_exit_status != 0:
            failures.append(f"stop_exit_status:{stop_exit_status}")
        if (
            not isinstance(wake_status, dict)
            or wake_status.get("storage") != "open"
            or pid_after_wake <= 0
            or pid_after_wake == pid_before_stop
        ):
            failures.append("restart_wake_failed")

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
