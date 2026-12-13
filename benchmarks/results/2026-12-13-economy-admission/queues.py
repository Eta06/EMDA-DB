"""Classify client-observed busy intervals against admin RPC intervals."""
from argparse import Namespace
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import time
import subprocess
import threading
from unittest.mock import patch

from emda_db import ServerError
from test_conditional_kv import _ServerFixture
from scripts.benchmarks.kv_competitors import soak


def trial(profile, wait, budget):
    args = Namespace(keys=128, interval=1, cycles=5, profile=profile)
    busy, windows = [], []
    operation = soak.operation

    def measured(session, kind, *rest):
        start = time.monotonic_ns()
        try:
            return operation(session, kind, *rest)
        except ServerError as exc:
            if exc.code == "busy":
                busy.append((kind, start, time.monotonic_ns()))
            raise

    with _ServerFixture() as server:
        config = json.loads(server.config_path.read_text())
        for project in config["projects"]:
            project.update(max_live_keys_per_store=4096, data_log_bytes=1 << 26, sql_log_bytes=1 << 26)
        config["projects"][1].update(economy_documents=True, economy_sql=True,
                                     economy_reclaim_wait_ms=wait)
        if budget is not None:
            config["projects"][1]["economy_admission_wait_ms"] = budget
        server.config_path.write_text(json.dumps(config))
        soak.require(server.restart() == 0, "initial stop failed")

        def connect():
            client = server.client(profile, "admin")
            request = client.request

            def timed(payload):
                start = time.monotonic_ns()
                response = request(payload)
                if payload.get("op") == "economy_reclaim":
                    windows.append((start, time.monotonic_ns()))
                return response

            client.request = timed
            return client

        model = {kind: [0] * args.keys for kind in soak.KINDS}
        with connect().open_session() as session:
            session.document_create("items", {"fields": []})
            session.sql("CREATE TABLE items (id INTEGER PRIMARY KEY, rev INTEGER NOT NULL)")
            for kind in soak.KINDS:
                for i in range(args.keys):
                    operation(session, kind, i, 0, None, "insert")
        samples = []
        stop = threading.Event()

        def sample():
            while not stop.wait(.25):
                samples.append(int(subprocess.check_output(
                    ["ps", "-o", "rss=", "-p", str(server.process.pid)])))

        monitor = threading.Thread(target=sample)
        monitor.start()
        try:
            with patch.object(soak, "operation", measured):
                result = soak.exercise(args, connect, model, ServerError)
        finally:
            stop.set()
            monitor.join()
        status = connect().project_status()
        diagnostics = status.get("economy_admission")
        soak.require(status["requests"]["busy"] == 0, "project admission saturated")
        for after_restart in (False, True):
            if after_restart:
                soak.require(server.restart() == 0, "unclean stop")
            with connect().open_session() as session:
                for kind, values in model.items():
                    for i, value in enumerate(values):
                        operation(session, kind, i, None, value, "read")
        soak.require(len(windows) == len(result["reclaims"]), "admin window mismatch")
        counts = Counter()
        for kind, start, end in busy:
            matched = any(start < right and end > left for left, right in windows)
            counts[kind + ("_overlap" if matched else "_outside")] += 1
        soak.require(len(busy) == sum(row.get("busy", {}).get("count", 0)
                                     for row in result["workers"].values()), "busy count mismatch")
        return dict(profile=profile, wait_ms=wait, budget=budget, admission=diagnostics,
                    rss_kib=samples, busy=counts, verified_per_phase=3 * args.keys,
                    binary=hashlib.sha256(Path(os.environ["EMDA_SERVER"]).read_bytes()).hexdigest(),
                    **result)


if __name__ == "__main__":
    for budget in (None, 250, 250, None):
        print(json.dumps(trial("economy", 250, budget)), flush=True)
    for profile in ("economy", "ordinary"):
        print(json.dumps(trial(profile, 0, None)), flush=True)
