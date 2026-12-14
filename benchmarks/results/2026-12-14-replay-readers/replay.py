"""Linux server process CPU and TLS request times. Adapted from kv_atomic_tls."""
import os
import select
from concurrent.futures import ThreadPoolExecutor
import ctypes
import importlib.util
import sys
import time
from contextlib import ExitStack
import hashlib

import json
from pathlib import Path
import platform
import secrets
import ssl
import tempfile
import shutil

from time import perf_counter_ns

from scripts import upgrade_drill as drill


def trial(binary, sdk, profile, rows, width, ca, root):
    target = 64 << 20
    # One-byte server prefix and eight key bytes. DB02 outer record
    # includes the count, nested headers and checksums.
    stride = target // (26 + width * (21 + 9 + 4096))
    publications = list(range(stride + 1, len(rows) // width + 1, stride))
    publish_cpu = []
    token = secrets.token_hex(32)
    spec = drill.build_project_spec(profile, token, data_log_bytes=1024 << 20,
                                    economy_bytes=1024 << 20 if profile == "economy" else None)
    spec["max_live_keys_per_store"] = len(rows) + 64
    config = drill.write_server_config(root / "config.json", data_root=drill.make_private_dir(root / "data"),
                                       tls_cert=ca, tls_key=ca.parent / "key.pem", projects=[spec])

    def connect(stack):
        proc, port = drill.start_server(stack, binary, config, "atomic", [])
        client = drill.make_client(sdk, port=port, project=profile, token=token, ca_file=ca)
        session = stack.enter_context(client.open_session())
        stream = session._stream
        if (stream.version() != "TLSv1.3" or (stream.group() or "").upper() != "X25519MLKEM768"
                or stream.cipher()[0] != "TLS_AES_256_GCM_SHA384"):
            raise RuntimeError("unexpected TLS parameters")
        return proc, session, client

    chunks = [rows[i:i + width] for i in range(0, len(rows), width)]
    samples = []
    with ExitStack() as stack:
        proc, session, client = connect(stack)
        session.kv_put("warm", b"warm")
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=1))
        reads = []

        def read_during_replay(previous, current):
            if not select.select([proc.stderr], [], [], 10)[0] or proc.stderr.readline() != "REPLAY\n":
                raise ValueError("missing publication marker")
            start = perf_counter_ns()
            result = reader.kv_get_many([previous[0], current[0], "warm"])
            end = perf_counter_ns()
            if result not in ([previous[1], None, b"warm"], [previous[1], current[1], b"warm"]):
                raise ValueError("incorrect committed read")
            return start, end, result[1] is not None

        clock = ctypes.c_int()
        if ctypes.CDLL(None).clock_getcpuclockid(proc.pid, ctypes.byref(clock)) != 0:
            raise RuntimeError("process CPU clock unavailable")
        cpu = time.clock_gettime_ns(clock.value)
        driver = time.process_time_ns()
        start = perf_counter_ns()
        for index, chunk in enumerate(chunks, 1):
            if index in publications:
                reader = stack.enter_context(client.open_session())
                if reader.kv_get("warm") != b"warm":
                    raise ValueError("reader preflight")
                future = pool.submit(read_during_replay, chunks[index-2][-1], chunk[0])
                publish_start = time.clock_gettime_ns(clock.value)
            before = perf_counter_ns()
            session.kv_put_many(chunk)
            ack = perf_counter_ns()
            samples.append(ack - before)
            if index in publications:
                publish_cpu.append(time.clock_gettime_ns(clock.value) - publish_start)
                begin, end, visible = future.result()
                reads.append(dict(start_ns=begin-before, end_ns=end-before, visible=visible))
                if reader.kv_get(chunk[0][0]) != chunk[0][1]:
                    raise ValueError("missing acknowledged value")
        elapsed = perf_counter_ns() - start
        driver = time.process_time_ns() - driver
        cpu = time.clock_gettime_ns(clock.value) - cpu
        status = Path(f"/proc/{proc.pid}/status").read_text().splitlines()
        peak = int(next(line for line in status if line.startswith("VmHWM:")).split()[1])
        io_counts = dict(line.split(": ") for line in Path(f"/proc/{proc.pid}/io").read_text().splitlines())
        proc.terminate()
        if proc.wait(timeout=10) != 0:
            raise RuntimeError("shutdown")
        markers = proc.stderr.read().splitlines()
        expected = []
        stats = json.loads(markers.pop().removeprefix("ECONOMY_STATS "))
        if any(stats[k] for k in ("worker_errors", "refused", "failed_groups", "capacity_rejections")):
            raise ValueError(stats)
        if markers != expected:
            raise ValueError((markers, expected))
    disk = sum(f.stat().st_size for f in root.rglob("*") if f.is_file())
    with ExitStack() as stack:
        before = perf_counter_ns()
        proc, session, client = connect(stack)
        if session.kv_get("warm") != b"warm":
            raise ValueError("warmup disappeared")
        reopen_ns = perf_counter_ns() - before
        before = perf_counter_ns()
        for i in range(0, len(rows), 16):
            keys, values = zip(*rows[i:i + 16])
            if session.kv_get_many(list(keys)) != list(values):
                raise ValueError(f"reopen mismatch at {profile} group {i}")
        reads_ns = perf_counter_ns() - before
    ordered = sorted(samples)
    return dict(reads=reads, stats=stats, reopen_ns=reopen_ns, reads_ns=reads_ns, publications=publications, disk=disk, write_bytes=int(io_counts["write_bytes"]), profile=profile, width=width, bytes_per_value=len(rows[0][1]), verified=len(rows),
                cpu_ns=cpu, driver_ns=driver, server_peak_kib=peak, commit_ns=samples, publish_cpu=publish_cpu,
                request_p99_us=ordered[(99*len(samples)-1)//100]/1000, requests=len(samples), wall_ns=elapsed, keys_s=round(len(rows) * 1e9 / elapsed, 1),
                request_p50_us=ordered[(len(samples)-1)//2] / 1000, request_max_us=ordered[-1] / 1000)


def load(arm, root):
    path = root / "sdk/python/emda_db.py"
    spec = importlib.util.spec_from_file_location(f"emda_{arm}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def counters():
    cg = Path("/sys/fs/cgroup")
    events = dict(line.split() for line in (cg / "memory.events").read_text().splitlines())
    result = {key: int(events[key]) for key in ("oom", "oom_kill", "max")}
    for kind in ("cpu", "io", "memory"):
        line = (cg / f"{kind}.pressure").read_text().splitlines()[0]
        result[kind + "_stall_us"] = int(line.split("total=")[1])
    return result


def main():
    server = Path("target/release/emda-server").resolve(strict=True)
    sdk = load("probe", Path.cwd())
    if Path("/sys/fs/cgroup/memory.max").read_text().strip() != str(64 << 20):
        raise ValueError("wrong memory cap")
    print(json.dumps(dict(server=hashlib.sha256(server.read_bytes()).hexdigest(),
                          sdk=hashlib.sha256(Path(sdk.__file__).read_bytes()).hexdigest(),
                          python=platform.python_version(), tls=ssl.OPENSSL_VERSION,
                          cpus=sorted(os.sched_getaffinity(0)), kernel=platform.release())), flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        drill.generate_self_signed_tls(base / "tls", [])
        size = 4096
        for groups, pairs in [(1024, 12)]:
            pool = [hashlib.shake_256(j.to_bytes(8, "big")).digest(size) for j in range(256)]
            rows = [(f"k{i:07}", pool[i % 256]) for i in range(groups * 16)]
            for pair in range(pairs):
                for arm in ("AB" if pair % 4 in (0, 3) else "BA"):
                    os.environ["EMDA_READ_ARM"] = arm
                    root = drill.make_private_dir(base / f"{size}-{pair}-{arm}")
                    before = counters()
                    data = trial(server, sdk, "economy", rows, 16, base / "tls/cert.pem", root)
                    after = counters()
                    if after["oom"] or after["oom_kill"]:
                        raise ValueError("OOM")
                    print(json.dumps(dict(pair=pair, arm=arm, **data,
                                          cgroup={k: v-before[k] for k, v in after.items()})), flush=True)
                    shutil.rmtree(root)


if __name__ == "__main__":
    main()
