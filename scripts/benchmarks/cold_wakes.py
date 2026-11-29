"""Measure shared-process cold admission against a disposable TLS fixture."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import platform
import secrets
import selectors
import ssl
import subprocess
import tempfile
import threading
import time

from emda_db import Client, ServerError


@contextmanager
def server(binary, config, *, single_project=False):
    command = [binary, "--single-project", config] if single_project else [binary, config]
    process = subprocess.Popen(command, stdout=subprocess.PIPE)
    try:
        with selectors.DefaultSelector() as ready:
            ready.register(process.stdout, selectors.EVENT_READ)
            if not ready.select(30):
                raise TimeoutError("fixture server did not become ready")
            line = process.stdout.readline().decode().strip()
        prefix = "READY 127.0.0.1:"
        if not line.startswith(prefix):
            raise RuntimeError(f"unexpected fixture startup response: {line!r}")
        yield int(line.removeprefix(prefix)), process.pid
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        process.stdout.close()


def run(root, args):
    projects = [f"cold-{n}" for n in range(args.projects)]
    ids = projects + ["warm"]
    heavy = set(projects[:len(projects) // 2]) if args.mixed else set()
    rows = {project: args.rows * (8 if project in heavy else 1) for project in projects}
    rows["warm"] = 0
    certificate = root / "cert.pem"
    private_key = root / "key.pem"
    subprocess.run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
        "-keyout", private_key, "-out", certificate,
    ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    tokens = {project: secrets.token_hex(32) for project in ids}
    data_root = root / "projects"
    data_root.mkdir(mode=0o700)
    configs = []
    for project in ids:
        key = root / f"{project}.key"
        key.write_bytes(secrets.token_bytes(32))
        key.chmod(0o600)
        configs.append({
            "id": project,
            "max_in_flight": 2,
            "data_log_bytes": 2 * rows[project] * args.value_bytes + (1 << 20),
            "sql_log_bytes": 1 << 20,
            "max_live_keys_per_store": rows[project] + 8,
            "store_key_file": str(key),
            "credentials": [{
                "id": "bench", "role": "admin", "expires_unix_seconds": 4102444800,
                "token_sha256": hashlib.sha256(bytes.fromhex(tokens[project])).hexdigest(),
            }],
        })
    config = {
        "bind": "127.0.0.1:0", "data_root": str(data_root),
        "tls_cert": str(certificate), "tls_key": str(private_key),
        "max_connections": 2 * len(ids), "timeout_ms": 5000,
        "max_concurrent_wakes": args.concurrent_wakes, "projects": configs,
    }
    server_config = root / "server.json"

    def clients(port):
        return {project: Client(host="127.0.0.1", port=port, server_name="localhost",
                                project=project, credential="bench", token=tokens[project],
                                ca_file=certificate, timeout=8) for project in ids}

    server_config.write_text(json.dumps(config))
    payload = b"p" * args.value_bytes
    with server(args.binary, server_config) as (port, _):
        handles = clients(port)

        def seed(project):
            client = handles[project]
            for row in range(rows[project]):
                client.kv_put(f"row-{row}", payload)
            client.kv_put("probe", b"value")

        with ThreadPoolExecutor(len(ids)) as pool:
            list(pool.map(seed, ids))

    log_sizes = {project: (data_root / project / "data/records.log").stat().st_size
                 for project in ids}
    for project_config in configs[:-1]:
        project_config["idle_timeout_ms"] = 250

    results = []
    if args.mixed:
        heavy_weight = args.concurrent_wakes - 1
        settings = [(len(projects), weight) for weight in (1, heavy_weight, heavy_weight, 1)]
    else:
        settings = [(size, 1) for size in (0, len(projects), len(projects), 0)]
    for queue_size, heavy_weight in settings:
        config["max_queued_wakes"] = queue_size
        if args.mixed:
            for project_config in configs:
                project_config["wake_weight"] = heavy_weight if project_config["id"] in heavy else 1
        server_config.write_text(json.dumps(config))
        with server(args.binary, server_config) as (port, _), ThreadPoolExecutor(len(ids)) as pool:
            handles = clients(port)
            for _ in range(args.rounds):
                stop = time.monotonic() + 5
                while any(handles[project].project_status()["storage"] != "closed"
                          for project in projects):
                    if time.monotonic() >= stop:
                        raise TimeoutError("fixture projects did not return to closed storage")
                    time.sleep(0.02)
                barrier = threading.Barrier(len(ids))

                def fetch(project):
                    barrier.wait(timeout=5)
                    start = time.monotonic_ns()
                    try:
                        value = handles[project].kv_get("probe")
                        if value != b"value":
                            raise ValueError(f"fixture read mismatch for {project}")
                        outcome = "ok"
                    except ServerError as error:
                        if error.code not in {"busy", "timeout"}:
                            raise
                        outcome = error.code
                    return {"project": project, "outcome": outcome,
                            "elapsed_us": (time.monotonic_ns() - start) // 1000}

                results.append({"max_queued_wakes": queue_size, "heavy_wake_weight": heavy_weight,
                                "requests": list(pool.map(fetch, ids))})
    with args.binary.open("rb") as executable:
        binary_sha256 = hashlib.file_digest(executable, "sha256").hexdigest()
    return {"platform": platform.platform(), "processor": platform.machine(),
            "python": platform.python_version(), "tls": ssl.OPENSSL_VERSION,
            "binary_sha256": binary_sha256,
            "concurrent_wakes": args.concurrent_wakes, "rounds_per_block": args.rounds,
            "rows_per_cold_project": args.rows, "value_bytes": args.value_bytes,
            "heavy_projects": sorted(heavy), "rows_per_project": rows,
            "data_log_bytes": log_sizes, "results": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--projects", type=int, default=8)
    parser.add_argument("--concurrent-wakes", type=int, default=2)
    parser.add_argument("--rows", type=int, default=128)
    parser.add_argument("--value-bytes", type=int, default=16384)
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--mixed", action="store_true",
                        help="compare equal and weighted queues with eightfold logs on half the projects")
    args = parser.parse_args()
    args.binary = args.binary.resolve(strict=True)
    if not (1 <= args.concurrent_wakes < args.projects <= 32
            and 1 <= args.rows <= 1024 and 1 <= args.value_bytes <= 32768
            and 1 <= args.rounds <= 50
            and (not args.mixed or (3 <= args.concurrent_wakes and args.rows <= 128))):
        parser.error("invalid fixture size or concurrency")
    previous_umask = os.umask(0o077)
    try:
        with tempfile.TemporaryDirectory(prefix="emda-cold-wakes.") as scratch:
            print(json.dumps(run(Path(scratch), args), indent=2))
    finally:
        os.umask(previous_umask)


if __name__ == "__main__":
    main()
