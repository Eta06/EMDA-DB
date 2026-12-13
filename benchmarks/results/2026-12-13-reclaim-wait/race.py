"""Run with sdk/python on PYTHONPATH and EMDA_SERVER set."""
import json
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

from test_conditional_kv import _ServerFixture, ServerError


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


with _ServerFixture() as server:
    config = json.loads(server.config_path.read_text())
    config["projects"][1]["economy_reclaim_wait_ms"] = 500
    server.config_path.write_text(json.dumps(config))
    check(server.restart() == 0, "unclean startup")
    winners = {}
    with ExitStack() as stack, ThreadPoolExecutor(9) as pool:
        def session(role):
            return stack.enter_context(server.client("economy", role).open_session())

        admin = session("admin")
        observer = session("admin")
        writers = [session("scoped-writer") for _ in range(8)]
        for i in range(128):
            admin.kv_put(f"padding/{i}", bytes([i])*8192)
        for i in range(6):
            key = f"app/race/{i}"
            gate = threading.Barrier(9, timeout=5)

            def attempt(idx):
                gate.wait()
                try:
                    writers[idx].kv_compare_put(key, None, bytes([idx]))
                    return "applied"
                except ServerError as error:
                    return error.code

            attempts = [pool.submit(attempt, idx) for idx in range(8)]
            reclaim = pool.submit(admin.request, {"op": "economy_reclaim", "grant_bytes": 0})
            until = time.monotonic() + 5
            while observer.project_status()["storage"] != "transitioning":
                check(not reclaim.done() and time.monotonic() < until, "missed reclaim")
            gate.wait()
            replies = [job.result() for job in attempts]
            reclaim.result()
            counts = Counter(replies)
            print(i, dict(counts), flush=True)
            check(counts["applied"] == 1 and counts["conflict"] == 7, "unexpected CAS outcomes")
            winners[key] = bytes([replies.index("applied")])
            check(observer.kv_get(key) == winners[key], "wrong winner")
    check(server.restart() == 0, "unclean restart")
    with server.client("economy", "admin").open_session() as reader:
        for key, expected in winners.items():
            check(reader.kv_get(key) == expected, "missing winner after restart")
        for i in range(128):
            check(reader.kv_get(f"padding/{i}") == bytes([i])*8192, "changed padding")
    print("verified", len(winners), "winners and 128 existing values after restart")
