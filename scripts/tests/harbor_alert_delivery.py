#!/usr/bin/env python3
"""Exercise Harbor checkpoint alerts through local Prometheus and Alertmanager."""

import argparse
from contextlib import ExitStack
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import secrets
import selectors
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import URLError
from urllib.request import urlopen


HARBOR = Path(__file__).resolve().parents[2] / "deploy" / "harbor"
sys.path.insert(0, str(HARBOR))
from project_checkpoints import Catalog, operator
from replica_follower import Follower

PROJECT = "alert-drill"
ALERT = "HarborCheckpointUnhealthy"
FILE_CAP = 65_536
SCAN_CAP = 262_144


def command(*args, expected=0):
    result = subprocess.run([str(arg) for arg in args], capture_output=True, text=True, timeout=15)
    if result.returncode != expected:
        raise RuntimeError(f"{args[0]} exited {result.returncode}, expected {expected}: {result.stderr}")
    return result.stdout


def write_config(path, config):
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def daemon(stack, root, name, *args):
    log = stack.enter_context((root / f"{name}.log").open("w"))
    process = subprocess.Popen([str(arg) for arg in args], stdout=log, stderr=log)
    stack.callback(stop, process)
    return process


def wait_http(url, process):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Service exited with {process.returncode} while starting: {url}")
        try:
            with urlopen(url, timeout=2) as reply:
                if reply.status == 200:
                    return
        except URLError:
            pass
        time.sleep(0.1)
    raise TimeoutError(f"Service did not become ready: {url}")


def seed_checkpoint(root, emda_server, cert, tls_key, archive_key):
    data_root = root / "projects"
    data_root.mkdir()
    config = write_config(root / "server.json", {
        "bind": "127.0.0.1:0", "data_root": str(data_root),
        "tls_cert": str(cert), "tls_key": str(tls_key), "max_connections": 8, "timeout_ms": 3000,
        "projects": [{
            "id": PROJECT, "data_log_bytes": FILE_CAP, "sql_log_bytes": FILE_CAP,
            "max_live_keys_per_store": 128, "max_in_flight": 1,
            "credentials": [{
                "id": "admin", "token_sha256": hashlib.sha256(secrets.token_bytes(32)).hexdigest(),
                "role": "admin", "expires_unix_seconds": int(time.time()) + 3600,
            }],
        }],
    })
    with subprocess.Popen([emda_server, config], stdout=subprocess.PIPE) as worker:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(worker.stdout, selectors.EVENT_READ)
                if not selector.select(timeout=10) or not worker.stdout.readline().startswith(b"READY "):
                    raise RuntimeError("EMDA checkpoint fixture could not start")
        finally:
            stop(worker)
    archive = root / "seed"
    command(emda_server, "encrypted-project-backup", data_root / PROJECT, archive, archive_key,
            FILE_CAP, SCAN_CAP)
    return archive


def receiver(stack, cert, key, token, events):
    class Webhook(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != "/notify" or not hmac.compare_digest(
                self.headers.get("Authorization", ""), f"Bearer {token}",
            ):
                self.send_error(403)
                return
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 64 * 1024:
                self.send_error(413)
                return
            message = json.loads(self.rfile.read(size))
            status = 503 if message["status"] == "firing" and not self.server.rejected else 204
            self.server.rejected |= status == 503
            self.send_response(status)
            self.end_headers()
            events.put((status, message))

        def log_message(self, *_args):
            pass

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Webhook))
    server.rejected = False
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    stack.callback(thread.join, 5)
    stack.callback(server.shutdown)
    return f"https://127.0.0.1:{server.server_port}/notify"


def daemon_addresses():
    with ExitStack() as stack:
        addresses = []
        for _ in range(3):
            listener = stack.enter_context(socket.socket())
            listener.bind(("127.0.0.1", 0))
            addresses.append(f"127.0.0.1:{listener.getsockname()[1]}")
        return addresses


def expect_notice(events, refresh, processes, status, code, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        refresh()
        if any(process.poll() is not None for process in processes):
            raise RuntimeError("A monitoring service stopped during delivery")
        try:
            response_code, message = events.get(timeout=2)
        except queue.Empty:
            continue
        if response_code == code and message["status"] == status:
            for alert in message["alerts"]:
                labels = alert["labels"]
                if (labels.get("alertname"), labels.get("project"), labels.get("severity"),
                    labels.get("state"), labels.get("job"), alert["status"]) == (
                    ALERT, PROJECT, "critical", "no_recovery_point", "harbor-operator", status,
                ):
                    return alert["fingerprint"]
        raise RuntimeError(f"Unexpected notification: HTTP {response_code}, {message}")
    raise TimeoutError(f"Expected {status} notification with HTTP {code}")


def drill(root, args):
    cert, tls_key = root / "cert.pem", root / "tls.key"
    command("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", 1,
            "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
            "-keyout", tls_key, "-out", cert)
    archive_key = root / "archive.key"
    archive_key.write_bytes(secrets.token_bytes(32))
    archive = seed_checkpoint(root, args.emda_server, cert, tls_key, archive_key)
    catalog, textfiles = root / "catalog", root / "metrics"
    catalog.mkdir()
    textfiles.mkdir()
    (textfiles / "expected.prom").write_text(
        f'emda_harbor_expected_signal{{project="{PROJECT}",signal="checkpoint"}} 1\n',
        encoding="utf-8",
    )
    call = operator(args.emda_server, archive_key, 10)
    followers = []
    for lane in ("data", "sql"):
        directory = root / lane
        directory.mkdir()
        follower = Follower(directory, directory, call, FILE_CAP, SCAN_CAP)
        follower.initialize(archive / f"{lane}.emda")
        followers.append(follower)

    def collect(expected):
        command(sys.executable, HARBOR / "project_checkpoints.py", catalog, args.emda_server,
                archive_key, SCAN_CAP, "status", root / "data", root / "sql", FILE_CAP, 600,
                "--verify", "--prometheus", PROJECT, "--prometheus-file", textfiles / "checkpoint.prom",
                expected=expected)

    token = secrets.token_urlsafe()
    token_file = root / "webhook.token"
    token_file.write_text(token, encoding="utf-8")
    events = queue.Queue()
    node_addr, prom_addr, manager_addr = daemon_addresses()
    with ExitStack() as stack:
        webhook = receiver(stack, cert, tls_key, token, events)
        manager_config = write_config(root / "alertmanager.yml", {
            "route": {"receiver": "operator-drill", "group_by": ["alertname", "project"],
                      "group_wait": "1s", "group_interval": "2s", "repeat_interval": "10m"},
            "receivers": [{"name": "operator-drill", "webhook_configs": [{
                "url": webhook, "send_resolved": True, "http_config": {
                    "tls_config": {"ca_file": str(cert)},
                    "authorization": {"credentials_file": str(token_file)},
                },
            }]}],
        })
        prom_config = write_config(root / "prometheus.yml", {
            "global": {"scrape_interval": "1s", "scrape_timeout": "1s", "evaluation_interval": "1s"},
            "rule_files": [str(HARBOR / "prometheus-alerts.yml")],
            "alerting": {"alertmanagers": [{"static_configs": [{"targets": [manager_addr]}]}]},
            "scrape_configs": [{"job_name": "harbor-operator", "static_configs": [{"targets": [node_addr]}]}],
        })
        collect(2)
        node = daemon(stack, root, "node-exporter", args.node_exporter,
                      f"--web.listen-address={node_addr}", "--collector.disable-defaults",
                      "--collector.textfile", f"--collector.textfile.directory={textfiles}")
        manager = daemon(stack, root, "alertmanager", args.alertmanager,
                         f"--config.file={manager_config}", f"--web.listen-address={manager_addr}",
                         f"--storage.path={root / 'alertmanager-data'}", "--cluster.listen-address=")
        prom = daemon(stack, root, "prometheus", args.prometheus, f"--config.file={prom_config}",
                      f"--web.listen-address={prom_addr}", f"--storage.tsdb.path={root / 'prometheus-data'}")
        wait_http(f"http://{node_addr}/metrics", node)
        wait_http(f"http://{manager_addr}/-/ready", manager)
        wait_http(f"http://{prom_addr}/-/ready", prom)
        processes = node, manager, prom
        started = time.monotonic()
        rejected = expect_notice(events, lambda: collect(2), processes, "firing", 503, 150)
        firing = expect_notice(events, lambda: collect(2), processes, "firing", 204, 20)
        firing_seconds = time.monotonic() - started

        def fetch(_start, target, _cap, _guard):
            target.write_bytes((archive / "manifest").read_bytes())
            return True

        result = Catalog(catalog, call).tick(followers, fetch, keep=1, scan_cap=SCAN_CAP)
        if result["status"] != "retained":
            raise RuntimeError(f"Checkpoint was not retained: {result}")
        recovered = time.monotonic()
        resolved = expect_notice(events, lambda: collect(0), processes, "resolved", 204, 20)
        if rejected != firing or firing != resolved:
            raise RuntimeError("Retry and resolution did not match the original alert")
        return {"alert": ALERT, "firing_after_seconds": round(firing_seconds, 2),
                "resolved_after_seconds": round(time.monotonic() - recovered, 2),
                "receiver_http_statuses": [503, 204, 204], "same_fingerprint": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("emda_server", type=Path)
    parser.add_argument("--prometheus", default="prometheus")
    parser.add_argument("--alertmanager", default="alertmanager")
    parser.add_argument("--node-exporter", default="node_exporter")
    args = parser.parse_args()
    args.emda_server = args.emda_server.resolve(strict=True)
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="emda-alert-drill-") as temp:
        root = Path(temp)
        try:
            print(json.dumps(drill(root, args), sort_keys=True))
        except Exception:
            for log in sorted(root.glob("*.log")):
                print(f"{log.name}\n" + "\n".join(log.read_text().splitlines()[-12:]), file=sys.stderr)
            raise


if __name__ == "__main__":
    main()
