"""Interrupt a disposable Linux server under mixed TLS writes and reconcile each writer."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time


def client(mode, iteration):
    from emda_db import Client, ConnectError, ResponseUnknownError, ServerError

    def connect():
        return Client(host="127.0.0.1", port=7443, project="kvbench-disposable-test",
                      server_name="localhost", token=os.environ["BENCH_TOKEN"],
                      credential="owner", ca_file="/ca", timeout=10)

    state = Path("/state")
    owner = connect()
    deadline = time.monotonic() + 12
    while True:
        try:
            owner.project_status()
            break
        except ConnectError:
            if time.monotonic() > deadline:
                raise
            time.sleep(.05)
    if mode == "init":
        owner.document_create("items", {"fields": []})
        owner.sql("CREATE TABLE items (id INTEGER PRIMARY KEY, rev INTEGER NOT NULL)")
        for i in range(3):
            owner.document_insert("items", str(i), {"rev": 0})
            owner.sql("INSERT INTO items VALUES (?, 0)", [i])
            owner.kv_put(str(i), b"0")
        return

    def read(session, kind, key):
        if kind == "kv":
            return int(session.kv_get(str(key)))
        if kind == "document":
            return session.document_get("items", str(key))["rev"]
        return session.sql_read("SELECT rev FROM items WHERE id = ?", [key])["rows"][0][0]

    if mode == "verify":
        records = json.loads((state / "results").read_text())
        with owner.open_session() as session:
            for r in records:
                actual = read(session, r["kind"], r["key"])
                if actual != r["ack"] and (r["unknown"] is None or actual != r["unknown"]):
                    raise RuntimeError(f"lost ACK or unexpected write: {r}, got {actual}")
                r["actual"] = actual
        print(json.dumps(records))
        return

    with owner.open_session() as session:
        initial = [read(session, ("kv", "document", "sql")[i % 3], i // 3) for i in range(9)]
    gate = threading.Barrier(9, timeout=10)

    def writer(index):
        kind, key = ("kv", "document", "sql")[index % 3], index // 3
        with connect().open_session() as session:
            ack = initial[index]
            ok = busy = 0
            unknown = None
            gate.wait()
            for step in range(1, 7500):
                rev = iteration * 10000 + step
                try:
                    if kind == "kv":
                        session.kv_compare_put(str(key), str(ack).encode(), str(rev).encode())
                    elif kind == "document":
                        session.document_replace("items", str(key), {"rev": rev})
                    else:
                        session.sql("UPDATE items SET rev=? WHERE id=?", [rev, key])
                except ServerError as error:
                    if error.code != "busy":
                        raise
                    busy += 1
                    time.sleep(.002)
                    continue
                except (ResponseUnknownError, OSError):
                    unknown = rev
                    break
                ack = rev
                ok += 1
                if ok == 200:
                    (state / f"ready-{index}").touch()
            return dict(kind=kind, key=key, ack=ack, unknown=unknown, ok=ok, busy=busy)

    with ThreadPoolExecutor(9) as pool:
        records = list(pool.map(writer, range(9)))
    (state / "results").write_text(json.dumps(records))


def run(binary, profile, root):
    from docker_lab import PY, ROOT, docker, sample, setup_emda
    server, token = setup_emda(root, profile, binary)
    if profile == "economy":
        path = root / "config"
        config = json.loads(path.read_text())
        config["projects"][0].update(economy_sql=True, economy_documents=True)
        path.write_text(json.dumps(config))
    report = dict(profile=profile, sha256=hashlib.sha256(binary.read_bytes()).hexdigest(), cycles=[])
    for index, signal in enumerate(("TERM", "KILL", "KILL", "TERM", None)):
        state = root / f"client-{index}"
        state.mkdir(mode=0o700)
        cid = docker("run", "-d", "--network=none", "--cpus=2", "--memory=64m",
                     "--memory-swap=64m", *server)
        try:
            def start(mode, path):
                return subprocess.Popen([
                    "docker", "run", "--rm", "--network", f"container:{cid}",
                    "-e", "BENCH_TOKEN", "-e", "PYTHONPATH=/sdk",
                    "-v", f"{ROOT}/sdk/python:/sdk:ro", "-v", f"{root}/cert:/ca:ro",
                    "-v", f"{path}:/state", "-v", f"{Path(__file__).resolve()}:/drive.py:ro",
                    PY, "python", "-B", "/drive.py", "client", mode, str(index + 1)],
                    env=dict(os.environ, BENCH_TOKEN=token), stdout=subprocess.PIPE, text=True)

            def wait(proc):
                result, _ = proc.communicate(timeout=60)
                if proc.returncode:
                    raise RuntimeError("client failed")
                return result

            if index == 0:
                wait(start("init", state))
            else:
                previous = root / f"client-{index - 1}"
                report["cycles"][-1]["writers"] = json.loads(wait(start("verify", previous)))
            if not signal:
                docker("stop", "--time", "20", cid)
                if docker("inspect", "-f", "{{.State.ExitCode}}", cid) != "0":
                    raise RuntimeError("unclean final shutdown")
                break
            proc = start("write", state)
            deadline = time.monotonic() + 30
            try:
                while len(list(state.glob("ready-*"))) != 9:
                    if proc.poll() is not None or time.monotonic() > deadline:
                        raise RuntimeError("writers did not reach the ACK barrier")
                    time.sleep(.01)
                counters = sample(cid)
                docker("kill", "--signal", signal, cid)
            finally:
                wait(proc)
            if docker("wait", cid) != ("137" if signal == "KILL" else "0"):
                raise RuntimeError("unexpected process exit")
            if docker("inspect", "-f", "{{.State.OOMKilled}}", cid) != "false":
                raise RuntimeError("out of memory")
            report["cycles"].append(dict(signal=signal, before_signal=counters))
        finally:
            docker("rm", "-fv", cid)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    if sys.argv[1] == "client":
        client(sys.argv[2], int(sys.argv[3]))
    elif len(sys.argv) == 3 and sys.argv[2] in ("ordinary", "economy"):
        from docker_lab import disk_scratch
        with disk_scratch() as folder:
            run(Path(sys.argv[1]).resolve(strict=True), sys.argv[2], Path(folder))
    else:
        raise SystemExit("usage: interrupt.py SERVER ordinary|economy")
