"""Run from the exported tree root, on a disposable Linux lab host."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import sys

from scripts.benchmarks.kv_competitors.docker_lab import PY, docker, setup_emda, sample, check_oom

ROOT = Path.cwd()
SERVER = ROOT / "measured-server"
LIMITS = ["--cpus=2", "--memory=512m", "--memory-swap=512m"]
CLIENT = """
from concurrent.futures import ThreadPoolExecutor
import json, os, sys, threading, time
from emda_db import Client
client = Client(host='127.0.0.1', port=7443, server_name='localhost',
    project='kvbench-disposable-test', credential='owner', token=os.environ['BENCH_TOKEN'],
    ca_file='/ca', timeout=10)
n = int(sys.argv[1])
count = 512
client.kv_put('warm', bytes(64))
gate = threading.Barrier(n, timeout=15)
def writer(lane):
    pairs = [(f'lane/{lane}/{i:08}', bytes([lane, i % 256]) * 32) for i in range(count)]
    with client.open_session() as session:
        gate.wait()
        start = time.time_ns()
        tick = time.monotonic_ns()
        for key, value in pairs:
            session.kv_put(key, value)
        elapsed = time.monotonic_ns() - tick
        end = time.time_ns()
        if abs(end-start-elapsed) > 1000000:
            raise RuntimeError('clock discontinuity')
        gate.wait()
        for key, value in pairs:
            if session.kv_get(key) != value:
                raise RuntimeError('read mismatch')
    return start, end
with ThreadPoolExecutor(n) as pool:
    results = list(pool.map(writer, range(n)))
print(json.dumps([min(a for a,b in results), max(b for a,b in results), n*count]))
"""


def measure(folder, profile, clients, traced):
    server, token = setup_emda(folder, profile, SERVER)
    if traced:
        options = ["--seccomp-bpf"] if "--filtered" in sys.argv else []
        server[-3:] = ["-v", f"{ROOT}/trace-tools:/tools:ro",
                       "-e", "LD_LIBRARY_PATH=/tools/usr/lib/x86_64-linux-gnu",
                       server[-3], "/tools/usr/bin/strace", *options, "-ff", "-qq", "-ttt", "-T",
                       "-s", "0", "-e", "trace=fsync,fdatasync,fsetxattr",
                       "-o", "/lab/sys", "/server", "/lab/config"]
    cid = docker("create", "--network=none", *LIMITS, *server)
    try:
        docker("start", cid)
        output = docker("run", "--rm", *LIMITS, "--network", f"container:{cid}",
                        "-v", f"{ROOT}/sdk/python:/sdk:ro", "-v", f"{folder}/cert:/ca:ro",
                        "-e", "BENCH_TOKEN", "-e", "PYTHONPATH=/sdk", PY,
                        "python", "-B", "-c", CLIENT, str(clients),
                        env=dict(os.environ, BENCH_TOKEN=token))
        check_oom("worker", sample(cid))
    finally:
        docker("rm", "-fv", cid)
    start, end, verified = json.loads(output)
    row = dict(profile=profile, clients=clients, traced=traced, verified=verified,
               wall_us=(end-start)/1000, puts_per_second=verified*1e9/(end-start))
    if traced:
        spans = []
        for path in folder.glob("sys.*"):
            for line in path.read_text().splitlines():
                match = re.fullmatch(r"(\d+)\.(\d{6}) (fsync|fdatasync|fsetxattr)\(.*\) += 0 <(\d+\.\d+)>", line)
                if not match:
                    if re.search(r"\b(fsync|fdatasync|fsetxattr)\(", line):
                        raise ValueError("unexpected syscall result")
                    continue
                sec, micro, op, duration = match.groups()
                ts = int(sec)*1000000 + int(micro)
                if start <= ts*1000 < end:
                    spans.append((ts, ts + round(float(duration)*1e6), op))
        for op in ("fsync", "fdatasync", "fsetxattr"):
            until = total = count = 0
            for a, b, kind in sorted(spans):
                if kind == op:
                    count += 1
                    total += max(0, min(b, end//1000) - max(until, a))
                    until = max(until, b)
            row[op] = dict(calls=count, union_us=total)
        if not row["fsync"]["calls"] or row["fsync"]["calls"] != row["fsetxattr"]["calls"]:
            raise ValueError(row)
    return row


if __name__ == "__main__":
    digest = hashlib.sha256(SERVER.read_bytes()).hexdigest()
    for n in (1, 4):
        for profile in ("ordinary", "economy"):
            for traced in (False, True, True, False):
                with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
                    print(json.dumps(dict(server=digest, **measure(Path(tmp), profile, n, traced))), flush=True)
