"""Attribute durable SQL write CPU across the EMDA hybrid TLS boundary."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import tempfile
from threading import Barrier
import time

from emda_db import Client, ServerError

from .cold_wakes import server
from .macos_process_resources import ProcessResources


CERTIFICATE_KEYS = {
    "rsa2048": ["rsa:2048"],
    "p256": ["ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-pkeyopt", "ec_param_enc:named_curve"],
}


def run(binary, root, status_control, certificate_key="rsa2048", atomic_requests=None, *,
        client_counts=(1, 3), single_row_requests=None, worker_usage=False, record_limits=False,
        request_cpu=False):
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
    workloads = [(1, 1), (1000, 1), (1, 64)]
    if status_control:
        workloads = [(1000, 0)]
    elif atomic_requests is not None:
        workloads = [(atomic_requests, 64)]
    elif single_row_requests is not None:
        workloads = [(single_row_requests, 1)]
    # Leave room for the schema records and transaction snapshot bounds.
    rows = sum(client_counts) * sum(requests * batch for requests, batch in workloads)
    if rows > 15_000:
        raise ValueError("requested workloads exceed 15,000 rows per fixture")
    max_in_flight = max(4, max(client_counts))
    max_connections = max(8, max_in_flight + 2)
    if status_control and max_in_flight > 4:
        # Fast clients can reconnect while their preceding TLS reply closes.
        max_connections = 2 * max_in_flight + 2
    config = root / "server.json"
    config.write_text(json.dumps({
        "bind": "127.0.0.1:0", "data_root": str(data), "tls_cert": str(cert), "tls_key": str(key),
        "max_connections": max_connections, "timeout_ms": 10000,
        "projects": [{
            "id": "bench", "max_in_flight": max_in_flight, "data_log_bytes": 1 << 20,
            **({"measure_request_cpu": True} if request_cpu else {}),
            "sql_log_bytes": 1 << 24, "max_live_keys_per_store": 16384,
            "credentials": [{"id": "owner", "role": "admin", "expires_unix_seconds": 4102444800,
                             "token_sha256": hashlib.sha256(bytes.fromhex(token)).hexdigest()}],
        }],
    }))

    def connect(port):
        return Client(host="127.0.0.1", port=port, server_name="localhost", project="bench",
                      credential="owner", token=token, ca_file=cert, timeout=10)

    start_server = partial(server, single_project=True) if worker_usage else server
    cases = []
    with start_server(binary, config) as (port, pid):
        idle = monitor.snapshot(pid)
        control = connect(port)
        for clients in client_counts:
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
                    limits = []
                    gate.wait()
                    for index in range(requests):
                        id = number * requests + index
                        start = time.perf_counter_ns()
                        try:
                            if status_control:
                                response = client.project_status()
                            elif batch == 1:
                                response = client.sql(prefix + "(?,?)", (id, id * 7))
                            else:
                                response = client.sql(batch_text[number][index])
                        except ServerError as error:
                            if not record_limits or error.code != "limit":
                                raise
                            limits.append(id)
                            continue
                        samples.append(time.perf_counter_ns() - start)
                        expected = (response.get("storage") == "open" if status_control
                                    else response == {"status": "inserted", "rows": batch})
                        if not expected:
                            raise ValueError(f"unexpected response: {response!r}")
                    return samples, limits

                usage_before = control.project_usage() if worker_usage or request_cpu else {}
                worker_before = usage_before.get("worker")
                with ThreadPoolExecutor(clients) as pool:
                    workers = [pool.submit(drive, i) for i in range(clients)]
                    before = monitor.snapshot(pid)
                    client_start = time.process_time_ns()
                    start = time.perf_counter_ns()
                    gate.wait()
                    results = [worker.result() for worker in workers]
                    elapsed = time.perf_counter_ns() - start
                    client_cpu = time.process_time_ns() - client_start
                    after = monitor.snapshot(pid)
                server_cpu = sum(after[key] - before[key] for key in ("user_ns", "system_ns"))
                if server_cpu < 0:
                    raise RuntimeError("server CPU counter moved backward")
                usage_after = control.project_usage() if worker_usage or request_cpu else {}
                worker_after = usage_after.get("worker")
                if worker_usage and (worker_before is None or worker_after is None):
                    raise ValueError("the dedicated worker did not return resource counters")
                samples = [latencies for latencies, _ in results]
                rejected = [request for _, limits in results for request in limits]
                cases.append({"certificate_key": certificate_key,
                              "limit_rejections": rejected,
                              "max_in_flight": max_in_flight, "max_connections": max_connections,
                              "worker_before": worker_before, "worker_after": worker_after,
                              "clients": clients, "requests_per_client": requests,
                              "rows_per_request": batch, "wall_ns": elapsed,
                              "client_samples_ns": samples, "client_cpu_ns": client_cpu,
                              "server_cpu_ns": server_cpu, "server_idle": idle,
                              "server_before": before, "server_after": after,
                              "verified_responses": clients * requests - len(rejected),
                              "table": table})
                if request_cpu:
                    cases[-1]["request_cpu_before"] = usage_before["request_cpu"]
                    cases[-1]["request_cpu_after"] = usage_after["request_cpu"]

    if status_control:
        for case in cases:
            case.pop("table")
        return cases
    with start_server(binary, config) as (port, _):
        control = connect(port)
        for case in cases:
            table = case.pop("table")
            count = case["clients"] * case["requests_per_client"] * case["rows_per_request"]
            rejected = set(case["limit_rejections"])
            batch = case["rows_per_request"]
            for start in range(0, count, 128):
                end = min(count, start + 128)
                rows = control.sql_read(f"SELECT id,val FROM {table} WHERE id >= ? AND id < ? "
                                        "ORDER BY id LIMIT 128", (start, end))["rows"]
                if rows != [[id, id * 7] for id in range(start, end) if id // batch not in rejected]:
                    raise ValueError(f"{table}: reopened rows differ")
            case["verified_rows_after_reopen"] = count - len(rejected) * batch
    return cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    workload = parser.add_mutually_exclusive_group()
    workload.add_argument("--status-control", action="store_true",
                          help="measure authenticated status calls without SQL or commits")
    workload.add_argument("--atomic-requests", type=int, choices=range(1, 33), metavar="COUNT",
                          help="run COUNT repeated 64-row atomic requests per client (1–32)")
    workload.add_argument("--single-row-requests", type=int, choices=range(1, 1001), metavar="COUNT",
                          help="run COUNT separate one-row durable commits per client (1–1,000)")
    parser.add_argument("--certificate-key", choices=CERTIFICATE_KEYS, default="rsa2048")
    parser.add_argument("--clients", type=int, nargs="+", choices=range(1, 33), default=(1, 3),
                        metavar="COUNT", help="run with each given client count (1–32)")
    parser.add_argument("--worker-usage", action="store_true",
                        help="record dedicated-process RAM and CPU before and after the workload")
    parser.add_argument("--record-limits", action="store_true",
                        help="record confirmed limit rejections without retry and verify persisted rows")
    parser.add_argument("--request-cpu", action="store_true",
                        help="enable and record per-project request thread CPU sampling")
    args = parser.parse_args()
    if args.status_control and args.record_limits:
        parser.error("--record-limits requires a write workload")
    if len(set(args.clients)) != len(args.clients):
        parser.error("--clients requires distinct counts")
    binary = args.server.resolve(strict=True)
    with tempfile.TemporaryDirectory() as root:
        for case in run(binary, Path(root), args.status_control, args.certificate_key,
                        args.atomic_requests, client_counts=args.clients,
                        single_row_requests=args.single_row_requests, worker_usage=args.worker_usage,
                        record_limits=args.record_limits, request_cpu=args.request_cpu):
            print(json.dumps(case))


if __name__ == "__main__":
    main()
