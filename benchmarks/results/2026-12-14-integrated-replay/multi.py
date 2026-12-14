"""Linux server process CPU and TLS request times. Adapted from kv_atomic_tls."""
import os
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
import subprocess
import mmap
import threading
from concurrent.futures import ThreadPoolExecutor
import signal
from time import perf_counter_ns

from scripts import upgrade_drill as drill


def resident(file):
    length = os.fstat(file.fileno()).st_size
    pages = (length + mmap.PAGESIZE - 1) // mmap.PAGESIZE
    buf = (ctypes.c_ubyte * pages)()
    libc = ctypes.CDLL(None, use_errno=True)
    with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_COPY) as mapping:
        addr = ctypes.addressof(ctypes.c_char.from_buffer(mapping))
        if libc.mincore(ctypes.c_void_p(addr), ctypes.c_size_t(length), buf):
            raise OSError(ctypes.get_errno(), "mincore")
    return sum(page & 1 for page in buf)


def evict(data):
    paths = [p for p in data.rglob("*") if p.is_file() and p.stat().st_size]
    before = after = 0
    for path in paths:
        with path.open("rb") as file:
            before += resident(file)
            os.fdatasync(file.fileno())
            os.posix_fadvise(file.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    for path in paths:
        with path.open("rb") as file:
            after += resident(file)
    if not paths or after:
        raise RuntimeError(f"unexpected cache state: {len(paths)} files, {after} pages")
    return [len(paths), before, after]


def trial(binary, sdk, profile, rows, width, ca, root):
    token = secrets.token_hex(32)
    spec = drill.build_project_spec(profile, token, data_log_bytes=1024 << 20,
                                    economy_bytes=1024 << 20 if profile == "economy" else None)
    spec["max_live_keys_per_store"] = len(rows) + 64
    config = drill.write_server_config(root / "config.json", data_root=drill.make_private_dir(root / "data"),
                                       tls_cert=ca, tls_key=ca.parent / "key.pem", projects=[spec])

    def connect(stack, writer=False):
        if writer:
            proc = stack.enter_context(subprocess.Popen(
                [str(binary), str(config)], stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, umask=0o077))
            stack.callback(proc.kill)
            port = drill.wait_ready_port(proc)
        else:
            proc, port = drill.start_server(stack, binary, config, "atomic", [])
        return proc, port

    def open_session(stack, port):
        client = drill.make_client(sdk, port=port, project=profile, token=token, ca_file=ca)
        session = stack.enter_context(client.open_session())
        stream = session._stream
        if (stream.version() != "TLSv1.3" or (stream.group() or "").upper() != "X25519MLKEM768"
                or stream.cipher()[0] != "TLS_AES_256_GCM_SHA384"):
            raise RuntimeError("unexpected TLS parameters")
        return session

    chunks = [rows[i:i + width] for i in range(0, len(rows), width)]
    samples = []
    with ExitStack() as stack:
        proc, port = connect(stack, writer=True)
        sessions = [open_session(stack, port) for _ in range(4)]
        session = sessions[0]
        session.kv_put("warm", b"warm")
        selection, = root.rglob("checkpoint.selection")
        old = selection.read_bytes()
        clock = ctypes.c_int()
        if ctypes.CDLL(None).clock_getcpuclockid(proc.pid, ctypes.byref(clock)) != 0:
            raise RuntimeError("process CPU clock unavailable")
        ready = threading.Barrier(5, timeout=15)
        go = threading.Event()

        def write(i):
            stream = sessions[i]
            local = []
            ready.wait()
            if not go.wait(15):
                raise RuntimeError("start timeout")
            for chunk in chunks[i::4]:
                before = perf_counter_ns()
                stream.kv_put_many(chunk)
                local.append(perf_counter_ns() - before)
            return local

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(write, i) for i in range(4)]
            ready.wait()
            cpu = time.clock_gettime_ns(clock.value)
            driver = time.process_time_ns()
            start = perf_counter_ns()
            go.set()
            lanes = [future.result() for future in futures]
            elapsed = perf_counter_ns() - start
            driver = time.process_time_ns() - driver
            cpu = time.clock_gettime_ns(clock.value) - cpu
        samples = [ns for lane in lanes for ns in lane]
        status = Path(f"/proc/{proc.pid}/status").read_text().splitlines()
        peak = int(next(line for line in status if line.startswith("VmHWM:")).split()[1])
        proc.kill()
        killed = proc.wait(timeout=10)
        if killed != -signal.SIGKILL:
            raise RuntimeError(f"wrong exit {killed}")
        log, = root.rglob("records.log")
        tail = log.stat().st_size
        paths = list(root.rglob("*.emda-run"))
        if len(paths) != 1:
            raise ValueError(f"expected one merged run {paths}")
        with paths[0].open("rb") as f:
            head = f.read(104)
        if head[:8] != b"EMDADLT2" or int.from_bytes(head[12:16], "little") != 1:
            raise ValueError("expected level-one run")
        if selection.read_bytes() == old:
            raise ValueError("selection unchanged")
        event = [line.strip() for line in proc.stderr if line.startswith("DELTA_TIMELINE step ")]
        merged_end = int.from_bytes(head[40:48], "little")
    cache = evict(root / "data")
    final = list(dict(rows).items())
    with ExitStack() as stack:
        restart = perf_counter_ns()
        proc, port = connect(stack)
        session = open_session(stack, port)
        if session.kv_get("warm") != b"warm":
            raise ValueError("warmup missing")
        first_read_ns = perf_counter_ns() - restart
        restart_status = Path(f"/proc/{proc.pid}/status").read_text().splitlines()
        restart_peak = int(next(line for line in restart_status if line.startswith("VmHWM:")).split()[1])
        for i in range(0, len(final), 16):
            keys, values = zip(*final[i:i + 16])
            if session.kv_get_many(list(keys)) != list(values):
                raise ValueError(f"reopen mismatch at {profile} group {i}")
    ordered = sorted(samples)
    return dict(cache=cache,killed=killed,first_read_ns=first_read_ns,restart_peak_kib=restart_peak,tail=tail-merged_end,merged_end=merged_end, event=event, profile=profile, width=width, bytes_per_value=len(rows[0][1]), verified=len(final),
                cpu_ns=cpu, driver_ns=driver, server_peak_kib=peak, commit_ns=samples,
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
        for size in [4096]:
            pool = [hashlib.shake_256(j.to_bytes(8, "big")).digest(size) for j in range(256)]
            if sys.argv[1:] == ["overwrite"]:
                rows = [(f"k{i % 256:07}", pool[(i + i // 256) % 256]) for i in range(51200)]
            elif not sys.argv[1:]:
                rows = [(f"k{i:07}", pool[i % 256]) for i in range(51200)]
            else:
                raise ValueError("expected no argument or overwrite")
            for pair, order in enumerate(["AC","CA","CA","AC"] * 2):
                for arm in order:
                    os.environ["EMDA_PROBE_DELTA_TIMELINE"] = "1"
                    os.environ["EMDA_PROBE_DELTA_REPLAY"] = "1" if arm == "C" else "0"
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
