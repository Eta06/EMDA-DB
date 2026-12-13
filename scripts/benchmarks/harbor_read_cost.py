"""Matched loopback GETs through Harbor and directly to one warm economy worker."""

import argparse
from contextlib import ExitStack, nullcontext
import hashlib
import json
import math
from pathlib import Path
import platform
import secrets
import ssl
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT / "scripts"), str(ROOT / "deploy/harbor")]
import upgrade_drill as drill
from route import Route, Server
from economy_harbor_acceptance import WORKER_IDENTITIES, generate_cert


class WarmWorker:
    def operate(self, action, worker):
        if (action, worker) != ("ensure", "local"):
            raise RuntimeError("unexpected lifecycle operation")
        return {"host": "127.0.0.1"}


class CountingServer(Server):
    # Only the accept thread increments this, before dispatching a handler.
    accepted = 0

    def get_request(self):
        connection = super().get_request()
        self.accepted += 1
        return connection


def cpu_sampler():
    if sys.platform == "darwin":
        from macos_process_resources import ProcessResources
        resources = ProcessResources()

        def sample(pid):
            snapshot = resources.snapshot(pid)
            return snapshot["user_ns"] + snapshot["system_ns"]
    else:
        if sys.platform != "linux":
            raise RuntimeError("CPU sampling requires Linux or macOS")
        import os
        ticks = os.sysconf("SC_CLK_TCK")

        def sample(pid):
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            return (int(fields[11]) + int(fields[12])) * 10**9 // ticks
    return sample


def measure(name, client, workload, server, cpu, worker, ingress, batch_size):
    def read(reader, key, expected):
        value = reader.kv_get_many(key) if batch else reader.kv_get(key)
        if value != expected:
            raise RuntimeError(f"incorrect value for {key}")

    batch = name.endswith("_batch")
    width = batch_size if batch else 1
    if batch:
        workload = [([key for key, _ in chunk], [v for _, v in chunk])
                    for i in range(0, len(workload), width)
                    for chunk in [workload[i:i + width]]]
    session = batch or name.endswith("session")
    samples = []
    with client.open_session() if session else nullcontext(client) as reader:
        for key, expected in workload[:16]:
            read(reader, key, expected)
        before = server.accepted
        w0, i0 = cpu(worker.pid), cpu(ingress.pid)
        start = time.perf_counter_ns()
        for key, expected in workload:
            then = time.perf_counter_ns()
            read(reader, key, expected)
            samples.append(time.perf_counter_ns() - then)
        elapsed = time.perf_counter_ns() - start
        w1, i1 = cpu(worker.pid), cpu(ingress.pid)
        accepted = server.accepted - before
    if name.startswith("direct") and accepted:
        raise RuntimeError("unexpected relay activity")
    samples.sort()
    n = len(samples)
    keys = n * width
    return {
        "arm": name, "verified": keys, "requests": n, "relay_accepts": accepted,
        "elapsed_ns": elapsed, "gets_s": keys * 1e9 / elapsed,
        "worker_cpu_us_get": (w1 - w0) / (1000 * keys),
        "ingress_cpu_us_get": (i1 - i0) / (1000 * keys),
        "p50_us": samples[math.ceil(n * .50) - 1] / 1000,
        "p99_us": samples[math.ceil(n * .99) - 1] / 1000,
    }


def run(binary, count, batch_size, worker_identity):
    cpu = cpu_sampler()
    sdk = drill.load_sdk(ROOT)
    log = []
    with tempfile.TemporaryDirectory(dir="/tmp") as directory, ExitStack() as stack:
        root = Path(directory)
        ingress_cert, ingress_key = drill.generate_self_signed_tls(root / "tls", log)
        cert, key = ingress_cert, ingress_key
        if worker_identity:
            cert, key = root / "worker.pem", root / "worker.key"
            generate_cert(cert, key, worker_identity)
        token = secrets.token_hex(32)
        spec = drill.build_project_spec("app", token, economy_bytes=32 << 20)
        config = drill.write_server_config(
            root / "worker.json", data_root=drill.make_private_dir(root / "data"),
            tls_cert=cert, tls_key=key, projects=[spec],
        )
        worker, port = drill.start_server(stack, binary, config, "worker", log)

        def client_at(address, ca):
            return drill.make_client(sdk, port=address, project="app", token=token, ca_file=ca)

        direct = client_at(port, cert)
        dataset = [(f"k/{i}", hashlib.sha512(str(i).encode()).digest()) for i in range(128)]
        with direct.open_session() as writer:
            for k, v in dataset:
                writer.kv_put(k, v)
        workload = [dataset[(i * 73) % len(dataset)] for i in range(count)]
        route = Route(WarmWorker(), {
            "preferred_worker": "local", "port": port, "max_connections": 16,
            "connection_seconds": 10, "ready_timeout_seconds": 5, "idle_seconds": None,
        }, lambda endpoint, timeout: direct.project_status()["storage"] == "open")
        address = str(root / "route.sock")
        server = stack.enter_context(CountingServer(address, route))
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        stack.callback(thread.join)
        stack.callback(server.shutdown)
        policy = root / "policy.json"
        policy.write_text(json.dumps({"projects": [{"id": "app", "credentials": spec["credentials"]}]}))
        path = root / "ingress.json"
        path.write_text(json.dumps({
            "bind": "127.0.0.1:0", "tls_cert": str(ingress_cert), "tls_key": str(ingress_key),
            "max_connections": 16, "timeout_ms": 5000, "credentials_poll_ms": 1000,
            "credentials_file": str(policy), "projects": [{
                "id": "app", "socket": address, "server_name": "localhost",
                "ca_file": str(cert), "max_in_flight": 4,
            }],
        }))
        ingress = subprocess.Popen([binary, "harbor-ingress", path], stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, umask=0o077)
        stack.callback(drill.stop_server, ingress, "ingress")
        harbor = client_at(drill.wait_ready_port(ingress), ingress_cert)
        arms = [("direct_session", direct), ("direct_single", direct),
                ("harbor_session", harbor), ("harbor_single", harbor)]
        if batch_size:
            arms[1] = ("direct_batch", direct)
            arms[3] = ("harbor_batch", harbor)
        return [measure(*arms[i], workload, server, cpu, worker, ingress, batch_size)
                for order in ("0132", "1203", "2310", "3021") for i in map(int, order)]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--count", type=int, default=512)
    parser.add_argument("--batch-size", type=int, help="replace single connections with session batches")
    parser.add_argument("--worker-identity", choices=WORKER_IDENTITIES,
                        help="use a separate worker leaf generated with OpenSSL 3.5+")
    args = parser.parse_args()
    if args.batch_size is not None and (not 1 <= args.batch_size <= 64 or args.count % args.batch_size):
        parser.error("batch size must be 1..64 and divide count")
    if not 16 <= args.count <= 4096:
        parser.error("count must be 16..4096")
    binary = args.binary.resolve(strict=True)
    print(json.dumps({
        "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "os": platform.system(), "release": platform.release(), "arch": platform.machine(),
        "python": platform.python_version(), "ssl": ssl.OPENSSL_VERSION,
        "batch_size": args.batch_size, "worker_identity": args.worker_identity or "shared-rsa2048",
        "trials": run(binary, args.count, args.batch_size, args.worker_identity),
    }, indent=2))
