"""Attribute durable SQL write CPU across the EMDA hybrid TLS boundary."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import tempfile
from threading import Barrier
import time

from emda_db import Client

from .cold_wakes import server
from .macos_process_resources import ProcessResources


CERTIFICATE_KEYS = {
    "rsa2048": ["rsa:2048"],
    "p256": ["ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-pkeyopt", "ec_param_enc:named_curve"],
}


def run(binary, root, status_control, certificate_key="rsa2048", atomic_requests=None):
    monitor = ProcessResources()
    data = root / "projects"
    data.mkdir(mode=0o700)
    cert, key = root / "cert.pem", root / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", *CERTIFICATE_KEYS[certificate_key],
                    "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                    "-keyout", key, "-out", cert],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    token = secrets.token_hex(32)
    config = root / "server.json"
    config.write_text(json.dumps({
        "bind": "127.0.0.1:0", "data_root": str(data), "tls_cert": str(cert), "tls_key": str(key),
        "max_connections": 8, "timeout_ms": 10000,
        "projects": [{
            "id": "bench", "max_in_flight": 4, "data_log_bytes": 1 << 20,
            "sql_log_bytes": 1 << 24, "max_live_keys_per_store": 16384,
            "credentials": [{"id": "owner", "role": "admin", "expires_unix_seconds": 4102444800,
                             "token_sha256": hashlib.sha256(bytes.fromhex(token)).hexdigest()}],
        }],
    }))

    def connect(port):
        return Client(host="127.0.0.1", port=port, server_name="localhost", project="bench",
                      credential="owner", token=token, ca_file=cert, timeout=10)

    cases = []
    with server(binary, config) as (port, pid):
        idle = monitor.snapshot(pid)
        control = connect(port)
        workloads = [(1, 1), (1000, 1), (1, 64)]
        if status_control:
            workloads = [(1000, 0)]
        elif atomic_requests is not None:
            workloads = [(atomic_requests, 64)]
        for clients in (1, 3):
            for requests, batch in workloads:
                table = f"write_{clients}_{requests}_{batch}"
                if not status_control:
                    control.sql(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, val INTEGER NOT NULL)")
                handles = [connect(port) for _ in range(clients)]
                prefix = f"INSERT INTO {table} VALUES "
                batch_text = []
                if batch > 1:
                    for client in range(clients):
                        first = client * requests * batch
                        batch_text.append([
                            prefix + ",".join(f"({id},{id * 7})" for id in range(start, start + batch))
                            for start in range(first, first + requests * batch, batch)
                        ])
                gate = Barrier(clients + 1, timeout=10)

                def drive(number):
                    client = handles[number]
                    samples = []
                    gate.wait()
                    for index in range(requests):
                        id = number * requests + index
                        start = time.perf_counter_ns()
                        if status_control:
                            response = client.project_status()
                        elif batch == 1:
                            response = client.sql(prefix + "(?,?)", (id, id * 7))
                        else:
                            response = client.sql(batch_text[number][index])
                        samples.append(time.perf_counter_ns() - start)
                        expected = (response.get("storage") == "open" if status_control
                                    else response == {"status": "inserted", "rows": batch})
                        if not expected:
                            raise ValueError(f"unexpected response: {response!r}")
                    return samples

                with ThreadPoolExecutor(clients) as pool:
                    workers = [pool.submit(drive, i) for i in range(clients)]
                    before = monitor.snapshot(pid)
                    client_start = time.process_time_ns()
                    start = time.perf_counter_ns()
                    gate.wait()
                    samples = [worker.result() for worker in workers]
                    elapsed = time.perf_counter_ns() - start
                    client_cpu = time.process_time_ns() - client_start
                    after = monitor.snapshot(pid)
                server_cpu = sum(after[key] - before[key] for key in ("user_ns", "system_ns"))
                if server_cpu < 0:
                    raise RuntimeError("server CPU counter moved backward")
                cases.append({"certificate_key": certificate_key,
                              "clients": clients, "requests_per_client": requests,
                              "rows_per_request": batch, "wall_ns": elapsed,
                              "client_samples_ns": samples, "client_cpu_ns": client_cpu,
                              "server_cpu_ns": server_cpu, "server_idle": idle,
                              "server_before": before, "server_after": after,
                              "verified_responses": clients * requests,
                              "table": table})

    if status_control:
        for case in cases:
            case.pop("table")
        return cases
    with server(binary, config) as (port, _):
        control = connect(port)
        for case in cases:
            table = case.pop("table")
            count = case["clients"] * case["requests_per_client"] * case["rows_per_request"]
            for start in range(0, count, 128):
                end = min(count, start + 128)
                rows = control.sql_read(f"SELECT id,val FROM {table} WHERE id >= ? AND id < ? "
                                        "ORDER BY id LIMIT 128", (start, end))["rows"]
                if rows != [[id, id * 7] for id in range(start, end)]:
                    raise ValueError(f"{table}: reopened rows differ")
            case["verified_rows_after_reopen"] = count
    return cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--status-control", action="store_true",
                        help="measure authenticated status calls without SQL or commits")
    parser.add_argument("--certificate-key", choices=CERTIFICATE_KEYS, default="rsa2048")
    parser.add_argument("--atomic-requests", type=int, choices=range(1, 33), metavar="COUNT",
                        help="run COUNT repeated 64-row atomic requests per client (1–32)")
    args = parser.parse_args()
    if args.status_control and args.atomic_requests is not None:
        parser.error("--status-control and --atomic-requests cover separate workloads")
    binary = args.server.resolve(strict=True)
    with tempfile.TemporaryDirectory() as root:
        for case in run(binary, Path(root), args.status_control, args.certificate_key,
                        args.atomic_requests):
            print(json.dumps(case))


if __name__ == "__main__":
    main()
