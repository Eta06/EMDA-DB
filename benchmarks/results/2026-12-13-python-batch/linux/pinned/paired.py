"""Linux loopback comparison with alternating bursts on two persistent sessions."""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
from statistics import mean, median
import sys
import time

import base
import emda_db
from test_conditional_kv import _PROFILES, _ServerFixture, _TOKENS


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def burst(session, keys, expected, samples):
    start = time.process_time_ns()
    for _ in range(100):
        then = time.perf_counter_ns()
        result = session.kv_get_many(keys)
        elapsed = time.perf_counter_ns() - then
        if result != expected:
            raise RuntimeError("wrong batch")
        samples.append(elapsed)
    return time.process_time_ns() - start


def pair(fx, profile, index, keys, expected):
    samples = {"A": [], "B": []}
    cpu = {"A": 0, "B": 0}
    order = "AB" if index % 2 == 0 else "BA"
    with ExitStack() as stack:
        sessions = {}
        for arm in order:
            sdk = base if arm == "A" else emda_db
            client = sdk.Client(host="127.0.0.1", port=fx.port, server_name="localhost",
                                project=profile, credential="reader", token=_TOKENS[profile, "reader"],
                                ca_file=fx.cert, timeout=5)
            sessions[arm] = stack.enter_context(client.open_session())
            burst(sessions[arm], keys, expected, [])
        for arm in (order + order[::-1]) * 10:
            cpu[arm] += burst(sessions[arm], keys, expected, samples[arm])
    for arm, times in samples.items():
        print(json.dumps(dict(profile=profile, pair=index, order=order, arm=arm,
                              count=len(times), mean=mean(times), p50=median(times),
                              p99=sorted(times)[1979], cpu=cpu[arm] / len(times))), flush=True)


distinct = "--distinct" in sys.argv or "--unicode" in sys.argv
prefix = "şirket" if "--unicode" in sys.argv else "objects"
keys = [f"{prefix}/{i:04d}" for i in range(64)] if distinct else ["64"] * 64
expected = [bytes([i]) * 64 for i in range(64)] if distinct else [bytes(range(64))] * 64
server, client = sorted(os.sched_getaffinity(0))
os.sched_setaffinity(0, {server})
with _ServerFixture() as fx:
    os.sched_setaffinity(0, {client})
    if os.sched_getaffinity(fx.process.pid) != {server} or os.sched_getaffinity(0) != {client}:
        raise RuntimeError("CPU affinity not applied")
    print(json.dumps(dict(server=digest(os.environ["EMDA_SERVER"]), base=digest(base.__file__),
                          candidate=digest(emda_db.__file__), server_cpu=server, client_cpu=client)), flush=True)
    for profile in _PROFILES:
        if distinct:
            with fx.client(profile, "writer").open_session() as writer:
                for key, value in zip(keys, expected):
                    writer.kv_put(key, value)
        else:
            fx.client(profile, "writer").kv_put("64", bytes(range(64)))
    for i in range(12):
        for profile in (_PROFILES if i % 4 < 2 else _PROFILES[::-1]):
            pair(fx, profile, i, keys, expected)
