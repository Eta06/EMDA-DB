"""Saturate one disposable economy project with distinct SQL inserts during reclaim."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
from threading import Barrier, BoundedSemaphore
from time import monotonic, monotonic_ns, sleep

from emda_db import ServerError
from test_conditional_kv import _ServerFixture
from scripts.benchmarks.kv_competitors.soak import operation, require, summary

WRITERS = 30
ROUNDS = 8


def insert(session, barrier, permits, index):
    barrier.wait(timeout=5)
    start = monotonic_ns()
    try:
        with permits:
            operation(session, "sql", index, index + 1, None, "insert")
        applied = True
    except ServerError as exc:
        if exc.code != "busy":
            raise
        applied = False
    return applied, (monotonic_ns() - start) // 1000


def trial(wait, width, cap):
    with _ServerFixture() as server:
        config = json.loads(server.config_path.read_text())
        require(config["max_connections"] == WRITERS + 2, "connection cap")
        project = next(p for p in config["projects"] if p["id"] == "economy")
        project.update(max_in_flight=cap, economy_sql=True, economy_reclaim_wait_ms=250)
        if wait is not None:
            project["economy_admission_wait_ms"] = wait
        server.config_path.write_text(json.dumps(config))
        require(server.restart() == 0, "initial stop")

        def connect():
            return server.client("economy", "admin").open_session()

        state = []
        reclaims = []
        waves = []
        permits = BoundedSemaphore(width)
        with ExitStack() as stack:
            observer = stack.enter_context(connect())
            observer.sql("CREATE TABLE items (id INTEGER PRIMARY KEY, rev INTEGER NOT NULL)")
            maintenance = stack.enter_context(connect())
            sessions = [stack.enter_context(connect()) for _ in range(WRITERS)]
            for session in sessions:
                require(session.project_status()["storage"] == "open", "warmup")
            with ThreadPoolExecutor(max_workers=WRITERS + 1) as pool:
                for cycle in range(ROUNDS):
                    barrier = Barrier(WRITERS + 1)
                    jobs = [pool.submit(insert, session, barrier, permits, cycle * WRITERS + i)
                            for i, session in enumerate(sessions)]
                    start = monotonic()
                    reclaim = pool.submit(maintenance.request, {"op": "economy_reclaim", "grant_bytes": 0})
                    while observer.project_status()["storage"] != "transitioning":
                        require(not reclaim.done() and monotonic() - start < 3, "missed transition")
                        sleep(.001)
                    released = monotonic()
                    barrier.wait(timeout=5)
                    result = reclaim.result()
                    require(result["new_bytes"] <= result["new_bound_bytes"], "reclaim bound")
                    reclaims.append(round(1000 * (monotonic() - start), 2))
                    state.extend(job.result() for job in jobs)
                    waves.append(round(1000 * (monotonic() - released), 2))
            status = observer.project_status()
            require(status["max_in_flight"] == cap, "project cap")
            info = status["economy_admission"]
            require(info["wait_ms"] == (wait or 50), "budget")
            rejected = sum(not ok for ok, _ in state)
            attributed = status["requests"]["busy"] + info["sql_storage_busy"]
            for key in ("statement", "transaction"):
                require(info[key]["deadline"] == 0, "request timeout")
                attributed += info[key]["expired"] + info[key]["full"]
            require(attributed == rejected, "unaccounted refusals")

        for restart in (False, True):
            if restart:
                require(server.restart() == 0, "unclean stop")
            with connect() as reader:
                for i, (ok, _) in enumerate(state):
                    operation(reader, "sql", i, None, i + 1 if ok else None, "read")
        require(len(state) == WRITERS * ROUNDS, "missing insert attempts")
        accepted = [us for ok, us in state if ok]
        refused = [us for ok, us in state if not ok]
        return dict(binary=hashlib.sha256(Path(os.environ["EMDA_SERVER"]).read_bytes()).hexdigest(),
                    writers=WRITERS, width=width, cap=cap, wave_ms=waves,
                    verified_per_phase=len(state), reclaim_ms=reclaims,
                    admission=info, project_busy=status["requests"]["busy"],
                    applied=summary(accepted) if accepted else {"count": 0},
                    busy=summary(refused) if refused else {"count": 0})


if __name__ == "__main__":
    for cap in (16, 6):
        for budget, width in ((None, 30), (250, 30), (250, 4), (None, 4),
                              (None, 4), (250, 4), (250, 30), (None, 30)):
            print(json.dumps(trial(budget, width, cap)), flush=True)
