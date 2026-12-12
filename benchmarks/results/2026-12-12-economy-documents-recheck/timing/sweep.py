"""Widened idle-close timing check, run on the Docker host beside harness.py.

repro.py shows outcomes only. This also shows whether the deadline really fell
inside a reclaim: the host records every time the server's `emda-idle` thread
gives up the CPU (voluntary_ctxt_switches), and the client stamps each reclaim
with CLOCK_MONOTONIC, which host and containers share. A wake strictly inside a
reclaim is a reaper pass on a Transitioning project, the lost-wake window.

One write phase (12,000 records, 2 rounds), then grant-0 reclaims at several
delays after the last request: many trials on one server, then one trial on
each of several fresh servers. No source is changed or instrumented.
"""
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time

lab = Path(__file__).resolve().parent
SAME_SERVER = ([0.3] * 3 + [1.95] * 20 +
               [1.85, 1.9, 1.93, 1.97, 1.99] * 3 + [2.05] * 2)
FRESH_SERVERS = 6


def client(port, delays):
    sys.path.insert(0, "/lab/src-copy/sdk/python")
    import emda_db
    token = json.loads((lab / "client.json").read_text())["token"]

    def connect():
        return emda_db.Client(host="127.0.0.1", port=port, server_name="localhost",
                              project="free", credential="owner", token=token,
                              ca_file="/lab/cert.pem", timeout=20)

    admin = connect()

    def touch():
        for _ in range(200):
            session = connect().open_session()
            try:
                session.kv_get("r00001")
                return
            except emda_db.ServerError as error:
                if error.code != "busy":
                    raise
                time.sleep(0.02)
            finally:
                session.close()
        raise RuntimeError("project stayed busy")

    def closed_after(limit):
        began = time.monotonic()
        while time.monotonic() - began < limit:
            if admin.project_status()["storage"] == "closed":
                return time.monotonic()
            time.sleep(0.02)
        return None

    out = []
    for delay in delays:
        touch()
        touch()
        touched = time.monotonic()
        time.sleep(delay)
        row = {"delay_s": delay, "touched": touched, "begin": time.monotonic()}
        try:
            result = admin.request({"op": "economy_reclaim", "grant_bytes": 0})
            row["folded_runs"] = result.get("folded_runs")
        except emda_db.ServerError as error:
            row["refused"] = error.code
        row["end"] = time.monotonic()
        closed = closed_after(15)
        row["closed"] = closed
        if closed is None:
            touch()
            row["closed_after_another_request"] = closed_after(10) is not None
        out.append(row)
    print("RACE " + json.dumps(out))


class IdleThread:
    """Timestamps of the server's emda-idle thread going back to sleep."""

    def __init__(self, container, docker):
        pid = docker("inspect", "--format", "{{.State.Pid}}", container)
        tasks = [t for t in Path(f"/proc/{pid}/task").iterdir()
                 if (t / "comm").read_text().strip() == "emda-idle"]
        assert len(tasks) == 1, tasks
        self.status = tasks[0] / "status"
        self.wakes = []
        self.max_gap = 0.0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def count(self):
        for line in self.status.read_text().splitlines():
            if line.startswith("voluntary_ctxt_switches"):
                return int(line.split()[1])
        raise ValueError("no counter")

    def loop(self):
        last, seen = self.count(), time.monotonic()
        while not self.stop.is_set():
            self.stop.wait(0.002)
            try:
                now_count = self.count()
            except OSError:
                return
            now = time.monotonic()
            self.max_gap = max(self.max_gap, now - seen)
            seen = now
            if now_count != last:
                self.wakes.append(now)
                last = now_count

    def finish(self):
        self.stop.set()
        self.thread.join()


def analyse(row, wakes):
    begin, end, touched = row.pop("begin"), row.pop("end"), row.pop("touched")
    closed = row.pop("closed")
    row["reclaim_start_after_touch_s"] = round(begin - touched, 3)
    row["reclaim_s"] = round(end - begin, 3)
    row["reclaim_end_after_touch_s"] = round(end - touched, 3)
    row["closed_after_reclaim_s"] = None if closed is None else round(closed - end, 3)
    row["closed_after_touch_s"] = None if closed is None else round(closed - touched, 3)
    # The margins exclude the wake that finishing the reclaim itself signals.
    inside = [round(w - touched, 3) for w in wakes if begin + 0.005 < w < end - 0.015]
    row["reaper_wakes_inside_reclaim_after_touch_s"] = inside
    return row


def host():
    import harness as h
    os.chmod(lab, 0o700)
    name = lab.name.replace(".", "-")
    binary = (lab / "emda-server").read_bytes()
    report = {"binary_sha256": hashlib.sha256(binary).hexdigest(), "status": "incomplete"}
    server = idle = None
    try:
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
            "id": "free", "max_in_flight": 16, "idle_timeout_ms": 2000,
            "max_live_keys_per_store": 2048, "data_log_bytes": 256 << 10,
            "sql_log_bytes": 64 << 10, "economy_data_bytes": 64 << 20, "economy_documents": True,
            "credentials": [{"id": "owner", "role": "admin", "expires_unix_seconds": 4102444800,
                             "token_sha256": hashlib.sha256(bytes.fromhex(token)).hexdigest()}],
        }
        (lab / "server.json").write_text(json.dumps({
            "bind": "127.0.0.1:0", "data_root": "/lab/projects", "tls_cert": "/lab/cert.pem",
            "tls_key": "/lab/key.pem", "max_connections": 32, "max_concurrent_wakes": 4,
            "max_queued_wakes": 8, "timeout_ms": 15000, "projects": [project]}))

        def container(tag, script, *args):
            output = h.docker(
                "run", "--rm", "--name", f"{name}-{tag}", "--network", "host",
                "-e", "PYTHONDONTWRITEBYTECODE=1", "-v", f"{lab}:/lab", h.CLIENT_IMAGE,
                "python", f"/lab/{script}", *args, timeout=420)
            return json.loads(output.splitlines()[-1].split(" ", 1)[1])

        server = h.Server(lab, "writer")
        report["write"] = container(
            "write", "harness.py", "client", "--lab", "/lab", "--sdk",
            "/lab/src-copy/sdk/python", "--port", server.port, "--phase", "write",
            "--records", 12000, "--rounds", 2)
        report["writer"] = server.stop()

        def trials(tag, delays):
            nonlocal server, idle
            server = h.Server(lab, f"{tag}-server")
            idle = IdleThread(server.container, h.docker)
            rows = container(tag, "sweep.py", "client", server.port, json.dumps(delays))
            idle.finish()
            rows = [analyse(row, idle.wakes) for row in rows]
            sampler_gap = round(idle.max_gap, 4)
            stopped = server.stop()
            server = idle = None
            return {"trials": rows, "sampler_max_gap_s": sampler_gap, "server": stopped}

        report["same_server"] = trials("same", SAME_SERVER)
        report["fresh_servers"] = [trials(f"fresh{n}", [1.95]) for n in range(1, FRESH_SERVERS + 1)]

        server = h.Server(lab, "verify-server")
        report["final_verify"] = container(
            "final", "harness.py", "client", "--lab", "/lab", "--sdk",
            "/lab/src-copy/sdk/python", "--port", server.port, "--phase", "kill",
            "--records", 12000, "--rounds", 2)
        report["verify_server"] = server.stop()
        server = None
        report["status"] = "complete"
    except BaseException as error:
        detail = getattr(error, "output", None)
        report["harness_error"] = f"{type(error).__name__}: {str(detail or error)[-3000:]}"
        if idle is not None:
            idle.finish()
        if server is not None:
            server.stop(kill=True)
    finally:
        for found in h.docker("ps", "-aq", "--filter", f"name=^{name}-").split():
            h.docker("rm", "-f", found)
    print("REPORT " + json.dumps(report).replace(str(lab), "<lab>"))


if __name__ == "__main__":
    if sys.argv[1:2] == ["client"]:
        client(int(sys.argv[2]), json.loads(sys.argv[3]))
    else:
        host()
