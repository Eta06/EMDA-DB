"""Local TLS reclaim latency, concurrent durable writers and idle control."""
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from test_conditional_kv import _ServerFixture

def value(i, revision):
    return bytes([i]) * 56 + revision.to_bytes(8, "little")

def check(ok):
    if not ok:
        raise RuntimeError("unexpected state or unclean restart")

def trial(binary, lanes, rounds):
    os.environ["EMDA_SERVER"] = str(binary.resolve())
    with _ServerFixture() as server:
        cfg = json.loads(server.config_path.read_text())
        cfg["projects"][1]["economy_reclaim_wait_ms"] = 500
        server.config_path.write_text(json.dumps(cfg))
        check(server.restart() == 0)
        keys = [f"app/writer/{i}" for i in range(4)]
        times = []
        with ExitStack() as stack:
            def connect():
                return stack.enter_context(server.client("economy", "admin").open_session())

            admin = connect()
            for i, key in enumerate(keys):
                admin.kv_put(key, value(i, 0))
            stop = threading.Event()
            ready = threading.Barrier(lanes + 1, timeout=5)

            def drive(i, client):
                ready.wait()
                for revision in range(1, 8001):
                    client.kv_put(keys[i], value(i, revision))
                    if stop.is_set():
                        return revision
                raise RuntimeError("session limit approaching")

            with ThreadPoolExecutor(4) as pool:
                jobs = [pool.submit(drive, i, connect()) for i in range(lanes)]
                try:
                    ready.wait()
                    for _ in range(rounds):
                        time.sleep(.005)
                        start = time.monotonic_ns()
                        result = admin.request({"op":"economy_reclaim", "grant_bytes":0})
                        times.append((time.monotonic_ns() - start) / 1e6)
                        check(result["live_keys"] == len(keys))
                finally:
                    stop.set()
            writes = [job.result() for job in jobs]
        check(server.restart() == 0)
        with server.client("economy", "admin").open_session() as reader:
            for i, key in enumerate(keys):
                check(reader.kv_get(key) == value(i, writes[i] if i < lanes else 0))
    return dict(lanes=lanes, writes=writes, ms=times, median_ms=statistics.median(times),
                binary=hashlib.sha256(binary.read_bytes()).hexdigest())

if __name__ == "__main__":
    for label in sys.argv[3]:
        for lanes in (4, 0):
            data = trial(Path(sys.argv[1 if label == "A" else 2]), lanes, 32)
            print(json.dumps(dict(arm=label, **data)), flush=True)
