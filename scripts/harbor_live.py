"""Single-project, loopback-only Harbor operator console. Python 3.15+."""
import argparse
from datetime import datetime, timezone
import getpass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import stat
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "sdk/python"))
from emda_db import Client, ConnectError, ServerError

WEB = ROOT / "apps/harbor"
FILES = {"/": "index.html", "/live.js": "live.js", "/theme.js": "theme.js",
         "/schema.js": "schema.js", "/assets/harbor.css": "assets/harbor.css",
         "/assets/harbor.js": "assets/harbor.js", "/assets/LICENSES.txt": "assets/LICENSES.txt"}
TYPES = {".js": "text/javascript", ".css": "text/css", ".html": "text/html", ".txt": "text/plain"}
POLICY = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
          "font-src data:; img-src data:; connect-src 'self'; frame-ancestors 'none'; "
          "base-uri 'none'; form-action 'none'; worker-src 'none'")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def assets():
    files = {route: (TYPES[Path(name).suffix], (WEB / name).read_bytes())
             for route, name in FILES.items()}
    mime, page = files["/"]
    entry = b'<script src="./assets/harbor.js" defer></script>'
    if page.count(entry) != 1 or page.count(b"connect-src 'none'") != 1:
        raise ValueError("Unexpected Harbor asset layout")
    files["/"] = mime, page.replace(entry, b'<script src="./live.js" defer></script>' + entry).replace(
        b"connect-src 'none'", b"connect-src 'self'")
    return files


def open_audit(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077):
            raise ValueError("Expected a private audit file")
        return os.fdopen(fd, "ab", buffering=0)
    except BaseException:
        os.close(fd)
        raise


def is_uint(value):
    # Keep counters exactly representable in Harbor's JavaScript client.
    return type(value) is int and 0 <= value < 2**53


def counters(result, fields):
    return (isinstance(result, dict) and result.keys() == fields
            and all(is_uint(value) for value in result.values()))


def valid_reclaim(result):
    fields = {"old_bytes", "new_bound_bytes", "new_bytes", "live_keys", "folded_runs"}
    return counters(result, fields) and result["new_bytes"] <= result["new_bound_bytes"]


def valid_refresh(status, usage):
    # Only a snapshot usable by Harbor (schema.js) can clear the ambiguity gate.
    if not isinstance(status, dict) or status.get("storage") not in ("open", "closed", "transitioning"):
        return False
    if status.get("idle_timeout_ms") is not None and not is_uint(status["idle_timeout_ms"]):
        return False
    required = {"data", "sql", "worker", "volume"}
    if not isinstance(usage, dict) or not required <= usage.keys() <= required | {"request_cpu", "economy_data"}:
        return False
    logs = {"records_file_bytes", "records_allocated_bytes", "log_limit_bytes"}
    if not all(counters(usage[name], logs) for name in ("data", "sql")):
        return False
    volume = usage["volume"]
    if volume is not None:
        if not counters(volume, {"capacity_bytes", "used_bytes", "available_bytes", "limit_bytes"}):
            return False
        minimum = max(1, volume["used_bytes"], volume["available_bytes"])
        if not minimum <= volume["capacity_bytes"] <= volume["limit_bytes"]:
            return False
    worker = usage["worker"]
    if worker is not None:
        if not isinstance(worker, dict) or "resident_bytes" not in worker:
            return False
        metrics = worker.copy()
        resident = metrics.pop("resident_bytes")
        if resident is not None and not is_uint(resident):
            return False
        if not counters(metrics, {"user_cpu_microseconds", "system_cpu_microseconds", "peak_resident_bytes"}):
            return False
    cpu = usage.get("request_cpu")
    if cpu is not None and not counters(cpu, {"cpu_microseconds", "sampled_requests"}):
        return False
    economy = usage.get("economy_data")
    if economy is None:
        return True
    if not isinstance(economy, dict):
        return False
    data = economy.copy()
    diagnostics = data.pop("diagnostics", None)
    return counters(data, {"limit_bytes", "used_bytes"}) and (
        diagnostics is None or counters(diagnostics, {
            "index_cache_hits", "index_cache_misses", "index_cache_bytes", "index_cache_limit_bytes",
            "worker_read_bytes", "worker_write_bytes", "worker_merges", "worker_folds"}))


class Operator:
    def __init__(self, client, project, credential, audit):
        self.client = client
        self.project = project
        self.credential = credential
        self.audit = audit
        self.gate = threading.Lock()
        self.needs_refresh = False

    def record(self, action, identifier, outcome):
        row = dict(time=now(), project=self.project, credential=self.credential,
                   action=action, request_id=identifier, outcome=outcome)
        data = (json.dumps(row) + "\n").encode()
        if self.audit.write(data) != len(data):
            raise OSError("Incomplete audit write")
        os.fsync(self.audit.fileno())

    def execute(self, body):
        if not isinstance(body, dict):
            return 400, "invalid_request"
        action = body.get("action")
        if action == "reclaim":
            if body != {"action": "reclaim", "confirmation": self.project}:
                return 400, "invalid_request"
        elif action not in ("refresh", "wake") or len(body) != 1:
            return 400, "invalid_request"
        if not self.gate.acquire(blocking=False):
            return 409, "busy"
        try:
            if self.needs_refresh and action != "refresh":
                return 409, "outcome_unknown"
            code, result = self.dispatch(action)
            if action == "refresh" and code == 200:
                self.needs_refresh = False
            elif code != 200 and result == "outcome_unknown":
                self.needs_refresh = True
            return code, result
        finally:
            self.gate.release()

    def dispatch(self, action):
        identifier = secrets.token_hex(16)
        changing = action != "refresh"
        if changing:
            try:
                self.record(action, identifier, "started")
            except OSError:
                return 503, "audit_unavailable"
        try:
            if action == "refresh":
                status = self.client.project_status()
                usage = self.client.project_usage()
                if not valid_refresh(status, usage):
                    return 502, "unavailable"
                result = dict(project=self.project, status=status, usage=usage, captured_at=now())
            elif action == "wake":
                result = self.client.project_wake()
                if result != {"storage": "open"}:
                    raise ValueError("Invalid wake response")
            else:
                result = self.client.request({"op": "economy_reclaim", "grant_bytes": 0})
                if not valid_reclaim(result):
                    raise ValueError("Invalid reclaim response")
            code = 200
        except ServerError as error:
            code, result = 409, error.code
            if changing and result in ("timeout", "outcome_unknown", "internal"):
                result = "outcome_unknown"
        except ConnectError:
            code, result = 503, "unavailable"
        except Exception:
            # No exception detail is allowed into the browser or the audit log.
            code, result = 502, "outcome_unknown" if changing else "unavailable"
        if changing:
            try:
                self.record(action, identifier, "completed" if code == 200 else result)
            except OSError:
                return 503, "outcome_unknown"
        return code, result


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # request lines may contain secrets

    def reply(self, code, data, mime="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Security-Policy", POLICY)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()
        self.wfile.write(data)

    def matches(self, header, expected):
        return self.headers.get_all(header) == [expected]

    def do_GET(self):
        if self.matches("Host", self.server.authority) and self.path in self.server.assets:
            mime, data = self.server.assets[self.path]
            return self.reply(200, data, mime)
        self.reply(404, b"{}")

    def do_POST(self):
        server = self.server
        auth = self.headers.get_all("Authorization", [])
        if (self.path != "/control" or not self.matches("Host", server.authority)
                or not self.matches("Origin", "http://" + server.authority)
                or len(auth) != 1 or not secrets.compare_digest(
                    auth[0].encode("latin1"), b"Bearer " + server.capability.encode())):
            return self.reply(403, b'{"ok":false,"error":"unauthorized"}')
        try:
            lengths = self.headers.get_all("Content-Length", [])
            if ("Transfer-Encoding" in self.headers or len(lengths) != 1
                    or not self.matches("Content-Type", "application/json")
                    or not lengths[0].isascii() or not lengths[0].isdigit()
                    or not 0 < int(lengths[0]) <= 2048):
                raise ValueError
            data = self.rfile.read(int(lengths[0]))
            if len(data) != int(lengths[0]):
                raise ValueError
            body = json.loads(data.decode("utf-8"))
        except (ValueError, RecursionError):
            return self.reply(400, b'{"ok":false,"error":"invalid_request"}')
        code, result = server.operator.execute(body)
        response = {"ok": code == 200, "result" if code == 200 else "error": result}
        self.reply(code, json.dumps(response, allow_nan=False).encode())


class Console(ThreadingHTTPServer):
    daemon_threads = False  # drain admitted maintenance on shutdown
    allow_reuse_address = False

    def __init__(self, operator):
        self.operator = operator
        self.assets = assets()
        self.capability = secrets.token_hex(32)
        self.slots = threading.BoundedSemaphore(12)
        super().__init__(("127.0.0.1", 0), Handler)
        self.authority = "127.0.0.1:" + str(self.server_port)

    def process_request(self, request, address):
        request.settimeout(5)
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        print("Harbor local connection interrupted.", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("host", "server-name", "ca-file", "project", "credential", "audit"):
        parser.add_argument("--" + flag, required=True)
    parser.add_argument("--port", type=int, required=True)
    args = vars(parser.parse_args())
    path = args.pop("audit")
    if not sys.stdout.isatty() or not sys.stdin.isatty():
        parser.error("Use a private interactive terminal for the local access link")
    try:
        client = Client(**args, token=getpass.getpass("Project admin token: "), timeout=30)
        client.project_status()
        with open_audit(path) as audit, Console(Operator(
                client, args["project"], args["credential"], audit)) as console:
            print("Private link (keep this terminal open, Ctrl-C to stop):")
            print(f"http://{console.authority}/#{console.capability}", flush=True)
            console.serve_forever()
    except KeyboardInterrupt:
        pass
    except ServerError as error:
        parser.error(f"Project status declined ({error.code})")
    except Exception:
        parser.error("Check the endpoint, TLS policy, admin credential, Harbor files and private audit path")


if __name__ == "__main__":
    main()
