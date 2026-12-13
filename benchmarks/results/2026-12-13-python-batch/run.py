"""Run with PYTHONPATH=sdk/python, EMDA_SERVER and the previous SDK as adjacent base.py."""
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import time

import base
import emda_db
from test_conditional_kv import _PROFILES, _ServerFixture, _TOKENS


control = "--control" in sys.argv
samples_per_session = 2000 if control else 300
order = "BAABABBAABBABAAB" if control else "ABBABAABBAABABBA"
shapes = [(64, 64)] if control else [(64, 64), (1984, 64), (32512, 4)]


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def trial(fx, sdk, profile, keys, expected):
    client = sdk.Client(host="127.0.0.1", port=fx.port, server_name="localhost",
                        project=profile, credential="reader", token=_TOKENS[profile, "reader"],
                        ca_file=fx.cert, timeout=5)
    samples = []
    with client.open_session() as session:
        for i in range(samples_per_session + 32):
            start = time.perf_counter_ns()
            actual = session.kv_get_many(keys)
            elapsed = time.perf_counter_ns() - start
            if actual != expected:
                raise RuntimeError("result mismatch")
            if i >= 32:
                samples.append(elapsed)
    return dict(mean=statistics.mean(samples), p50=statistics.median(samples), p99=sorted(samples)[samples_per_session * 99 // 100 - 1])


print(json.dumps(dict(server=digest(os.environ["EMDA_SERVER"]), base=digest(base.__file__),
                      candidate=digest(emda_db.__file__))), flush=True)
with _ServerFixture() as fx:
    payloads = {str(n): bytes(range(256)) * (n // 256) + bytes(range(n % 256))
                for n in (64, 1984, 32512)}
    for profile in _PROFILES:
        writer = fx.client(profile, "writer")
        for key, value in payloads.items():
            writer.kv_put(key, value)
    for n, count in shapes:
        keys = [str(n)] * count
        expected = [payloads[str(n)]] * count
        for profile in _PROFILES:
            for arm in order:
                timings = trial(fx, base if arm == "A" else emda_db, profile, keys, expected)
                print(json.dumps(dict(profile=profile, size=n, count=count, arm=arm, **timings)), flush=True)
