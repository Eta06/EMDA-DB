"""Supplement to economy_documents_acceptance.py, run on the Docker host.

Lives beside a copy of the harness, the built emda-server and sdk/python in a
private lab directory. It reuses the harness's Server, Sampler and client role.

1. SIGKILL directly after the write phase, with no reclaim first, so the
   restart has a real log tail beyond the last published run to replay.
2. Idle close around a grant-0 reclaim. Control: the reclaim starts 0.3 s after
   the last request. Race: it starts 1.95 s after, so the 2 s idle deadline
   falls while the project is Transitioning.
"""
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

lab = Path(__file__).resolve().parent


# ------------------------------------------------------------ container client

def race(port, delay):
    sys.path.insert(0, "/lab/src-copy/sdk/python")
    import emda_db
    token = json.loads((lab / "client.json").read_text())["token"]

    def client():
        return emda_db.Client(host="127.0.0.1", port=port, server_name="localhost",
                              project="free", credential="owner", token=token,
                              ca_file="/lab/cert.pem", timeout=20)

    admin = client()

    def touch():
        for _ in range(200):
            session = client().open_session()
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
                return round(time.monotonic() - began, 2)
            time.sleep(0.05)
        return None

    touch()  # wake if closed
    touch()  # reference request for the idle deadline
    time.sleep(delay)
    began = time.monotonic()
    result = admin.request({"op": "economy_reclaim", "grant_bytes": 0})
    out = {"delay_s": delay, "reclaim_s": round(time.monotonic() - began, 3),
           "folded_runs": result.get("folded_runs"),
           "closed_after_s": closed_after(15)}
    if out["closed_after_s"] is None:
        touch()  # later traffic on the open project
        out["closed_after_another_request_s"] = closed_after(10)
        out["storage"] = admin.project_status()["storage"]
    print("RACE " + json.dumps(out))


# ------------------------------------------------------------------------ host

def host():
    import harness as h
    os.chmod(lab, 0o700)
    name = lab.name.replace(".", "-")
    binary = (lab / "emda-server").read_bytes()
    report = {"binary_sha256": hashlib.sha256(binary).hexdigest(), "status": "incomplete"}
    server = None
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

        def client(phase):
            return container(f"client-{phase}", "harness.py", "client", "--lab", "/lab", "--sdk",
                             "/lab/src-copy/sdk/python", "--port", server.port, "--phase", phase,
                             "--records", 12000, "--rounds", 2)

        def files():
            data = lab / "projects/free/data"
            return {str(p.relative_to(data)): p.stat().st_size
                    for p in sorted(data.rglob("*")) if p.is_file()}

        server = h.Server(lab, "writer")
        report["write"] = client("write")
        report["writer"] = server.stop(kill=True)
        report["files_at_kill"] = files()

        server = h.Server(lab, "replay")
        report["replay_after_kill"] = client("kill")
        report["trials"] = [container(f"control{n}", "repro.py", "race", server.port, 0.3)
                            for n in (1, 2)]
        report["trials"].append(container("race1", "repro.py", "race", server.port, 1.95))
        report["replay_server"] = server.stop()
        for n in (2, 3):
            server = h.Server(lab, f"race{n}-server")
            report["trials"].append(
                container(f"race{n}", "repro.py", "race", server.port, 1.95))
            server.stop()
        server = None
        report["status"] = "complete"
    except BaseException as error:
        detail = getattr(error, "output", None)
        report["harness_error"] = f"{type(error).__name__}: {str(detail or error)[-3000:]}"
        if server is not None:
            server.stop(kill=True)
    finally:
        for found in h.docker("ps", "-aq", "--filter", f"name=^{name}-").split():
            h.docker("rm", "-f", found)
    print("REPORT " + json.dumps(report).replace(str(lab), "<lab>"))


if __name__ == "__main__":
    if sys.argv[1:2] == ["race"]:
        race(int(sys.argv[2]), float(sys.argv[3]))
    else:
        host()
