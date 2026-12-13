"""One persistent authenticated session per process. No retries."""
import hashlib
import json
import multiprocessing as mp
from pathlib import Path
import random
import sys
import time

from emda_db import Client

N = 1_000_000
ROUNDS = 600
READS = 5


def connect(port):
    return Client(host="127.0.0.1", port=port, server_name="localhost",
                  project="points", credential="owner", ca_file="/client/cert.pem",
                  token=Path("/client/token").read_text(), timeout=15).open_session()


def require(ok):
    if not ok:
        raise RuntimeError("unexpected value or connection")


def entry(n):
    return f"{n:015}", n.to_bytes(8) + bytes([n % 251]) * 56


def marker(n):
    return f"receipt/{n:06}", hashlib.sha512(n.to_bytes(8)).digest()


def check(session, pair):
    key, value = pair
    require(session.kv_get(key) == value)


def worker(port, lane, gate, output):
    try:
        rng = random.Random(0x5EED0003 + lane)
        jobs = ([entry(rng.randrange(N)) for _ in range(ROUNDS * READS)] if lane else
                [marker(i) for i in range(ROUNDS)])
        digest = hashlib.sha256()
        for key, value in jobs:
            digest.update(key.encode())
            digest.update(value)
        times = []
        with connect(port) as session:
            stream = session._stream
            require(stream.version() == "TLSv1.3" and stream.group().upper() == "X25519MLKEM768"
                    and stream.cipher()[0] == "TLS_AES_256_GCM_SHA384")
            check(session, entry(lane))
            gate.wait()
            start = time.monotonic_ns()
            for i in range(ROUNDS):
                gate.wait()
                if lane:
                    for j in range(i * READS, (i + 1) * READS):
                        key, expected = jobs[j]
                        t = time.monotonic_ns()
                        result = session.kv_get(key)
                        times.append((t, time.monotonic_ns() - t))
                        require(result == expected)
                else:
                    key, value = jobs[i]
                    time.sleep(0.00008)
                    t = time.monotonic_ns()
                    session.kv_put(key, value)
                    times.append((t, time.monotonic_ns() - t))
            end = time.monotonic_ns()
        output.put((lane, start, end, times, digest.hexdigest()))
    except BaseException:
        gate.abort()
        raise


def run(port, readers):
    with connect(port) as session:
        for n in (0, 1, N // 2, N - 1):
            check(session, entry(n))
        require(not session.kv_keys("receipt/")["keys"])
    ctx = mp.get_context("spawn")
    gate = ctx.Barrier(readers + 1, timeout=20)
    output = ctx.Queue()
    children = [ctx.Process(target=worker, args=(port, lane, gate, output))
                for lane in range(readers + 1)]
    try:
        for proc in children:
            proc.start()
        results = sorted(output.get(timeout=45) for _ in children)
        for proc in children:
            proc.join(10)
            require(proc.exitcode == 0)
    finally:
        for proc in children:
            if proc.is_alive():
                proc.kill()
                proc.join()
    require([r[0] for r in results] == list(range(readers + 1)))
    zero = min(r[1] for r in results)
    return dict(elapsed_ns=max(r[2] for r in results) - zero,
                lanes=[[duration for _, duration in r[3]] for r in results],
                starts=[[t - zero for t, _ in r[3]] for r in results],
                workloads=[r[4] for r in results])


if __name__ == "__main__":
    port, readers = map(int, sys.argv[1:])
    if readers:
        print(json.dumps(run(port, readers)))
    else:
        with connect(port) as session:
            for n in range(ROUNDS):
                check(session, marker(n))
            for n in (0, 1, N // 2, N - 1):
                check(session, entry(n))
        print(json.dumps(dict(reopened=ROUNDS)))
