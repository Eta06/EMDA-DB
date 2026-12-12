"""Exercise concurrent writes across grant-zero reclaim on one disposable worker."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import hashlib
import json
import os
import sys
import tempfile
import threading
import time


def client():
    from emda_db import Client, ServerError

    def connect():
        return Client(host="127.0.0.1", port=7443, server_name="localhost",
                      project="kvbench-disposable-test", credential="owner",
                      token=os.environ["BENCH_TOKEN"], ca_file="/ca", timeout=15)

    deadline = time.monotonic() + 15
    admin = connect()
    while True:
        try:
            admin.project_status()
            break
        except Exception:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.1)
    admin.document_create("items", {"fields": []})
    admin.sql("CREATE TABLE items (id INTEGER PRIMARY KEY, rev INTEGER NOT NULL)")
    count = 24
    for i in range(count):
        admin.sql("INSERT INTO items VALUES (?, ?)", [i, 0])
        admin.document_insert("items", str(i), {"rev": 0})
        admin.kv_put(str(i), b"0")
    started = threading.Barrier(7, timeout=15)
    stop = threading.Event()

    def drive(worker):
        kind = ("kv", "document", "sql")[worker % 3]
        keys = list(range(worker // 3, count, 2))
        model = dict.fromkeys(keys, 0)
        samples = {"ok": [], "busy": []}
        rev = 0
        conn = connect()
        started.wait()
        while not stop.is_set():
            with conn.open_session() as session:
                for _ in range(1000):
                    if stop.is_set():
                        break
                    rev += 1
                    i = keys[rev % len(keys)]
                    t = time.monotonic_ns()
                    try:
                        if kind == "kv":
                            session.kv_put(str(i), str(rev).encode())
                        elif kind == "document":
                            session.document_replace("items", str(i), {"rev": rev})
                        else:
                            session.sql("UPDATE items SET rev = ? WHERE id = ?", [rev, i])
                        model[i] = rev
                        status = "ok"
                    except ServerError as error:
                        if error.code != "busy":
                            raise
                        status = "busy"
                    samples[status].append((time.monotonic_ns() - t) // 1000)
                    if status == "busy":
                        time.sleep(.01)
        return kind, model, samples

    phases = []
    with ThreadPoolExecutor(6) as pool:
        workers = [pool.submit(drive, i) for i in range(6)]
        try:
            started.wait()
            for _ in range(5):
                time.sleep(10)
                t = time.monotonic()
                result = admin.request({"op": "economy_reclaim", "grant_bytes": 0})
                phases.append(dict(seconds=time.monotonic() - t, result=result))
        finally:
            stop.set()
    summaries = {}
    for future in workers:
        kind, model, samples = future.result()
        if not samples["ok"]:
            raise RuntimeError("writer made no progress")
        for status, values in samples.items():
            summaries.setdefault(kind + "_" + status, []).extend(values)
        for i, rev in model.items():
            if kind == "kv":
                actual = int(admin.kv_get(str(i)))
            elif kind == "document":
                actual = admin.document_get("items", str(i))["rev"]
            else:
                actual = admin.sql_read("SELECT rev FROM items WHERE id = ?", [i])["rows"][0][0]
            if actual != rev:
                raise RuntimeError(f"{kind} acknowledged state mismatch for {i}")
    for name, data in list(summaries.items()):
        data.sort()
        summaries[name] = {"count": len(data), "p99_us": data[(99 * len(data) - 1)//100] if data else None,
                           "max_us": max(data, default=None)}
    print(json.dumps(dict(verified=count * 3, phases=phases, requests=summaries)))


def run(binary, folder):
    from docker_lab import PY, ROOT, docker, sample, setup_emda
    server, token = setup_emda(folder, "economy", binary)
    config = folder / "config"
    obj = json.loads(config.read_text())
    obj["projects"][0].update(economy_documents=True, economy_sql=True)
    config.write_text(json.dumps(obj))
    cid = docker("run", "-d", "--network=none", "--cpus=2", "--memory=64m",
                 "--memory-swap=64m", *server)
    try:
        result = docker("run", "--rm", "--network", f"container:{cid}", "-e", "BENCH_TOKEN",
                        "-v", f"{folder}/cert:/ca:ro", "-v", f"{ROOT}/sdk/python:/sdk:ro",
                        "-v", f"{Path(__file__).resolve()}:/drive.py:ro", "-e", "PYTHONPATH=/sdk",
                        PY, "python", "-B", "/drive.py", "client",
                        env=dict(os.environ, BENCH_TOKEN=token))
        print(json.dumps(dict(binary=hashlib.sha256(binary.read_bytes()).hexdigest(),
                              report=json.loads(result), cgroup=sample(cid)), indent=2))
    finally:
        docker("rm", "-fv", cid)


if __name__ == "__main__":
    if sys.argv[1] == "client":
        client()
    else:
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(sys.argv[1]).resolve(strict=True), Path(tmp))
