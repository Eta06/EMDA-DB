"""Linux server process CPU and TLS request times. Adapted from kv_atomic_tls."""
import ctypes
import os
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
from time import monotonic_ns

from scripts import upgrade_drill as drill


def trial(binary, sdk, profile, rows, width, ca, root, traced):
    token = secrets.token_hex(32)
    spec = drill.build_project_spec(profile, token, data_log_bytes=256 << 20,
                                    economy_bytes=256 << 20 if profile == "economy" else None)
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
        return proc, session

    chunks = [rows[i:i + width] for i in range(0, len(rows), width)]
    samples = []
    windows = []
    trace = root / "sync.txt"
    with ExitStack() as stack:
        if traced:
            os.environ["PROBE_SYNC_FILE"] = str(trace)
        try:
            proc, session = connect(stack)
        finally:
            os.environ.pop("PROBE_SYNC_FILE", None)
        session.kv_put("warm", b"warm")
        clock = ctypes.c_int()
        if ctypes.CDLL(None).clock_getcpuclockid(proc.pid, ctypes.byref(clock)) != 0:
            raise RuntimeError("process CPU clock unavailable")
        cpu = time.clock_gettime_ns(clock.value)
        driver = time.process_time_ns()
        start = monotonic_ns()
        for chunk in chunks:
            before = monotonic_ns()
            session.kv_put_many(chunk)
            after = monotonic_ns()
            samples.append(after - before)
            windows.append((before - start, after - start))
        elapsed = monotonic_ns() - start
        driver = time.process_time_ns() - driver
        cpu = time.clock_gettime_ns(clock.value) - cpu
        status = Path(f"/proc/{proc.pid}/status").read_text().splitlines()
        peak = int(next(line for line in status if line.startswith("VmHWM:")).split()[1])
    with ExitStack() as stack:
        proc, session = connect(stack)
        for i in range(0, len(rows), 16):
            keys, values = zip(*rows[i:i + 16])
            if session.kv_get_many(list(keys)) != list(values):
                raise ValueError(f"reopen mismatch at {profile} group {i}")
    events = []
    if traced:
        for line in trace.read_text().splitlines():
            a,b = map(int, line.split())
            events.append((a-start, b-start))
    elif trace.exists():
        raise ValueError("trace in control")
    ordered = sorted(samples)
    return dict(profile=profile, width=width, bytes_per_value=len(rows[0][1]), verified=len(rows),
                cpu_ns=cpu, driver_ns=driver, server_peak_kib=peak, windows=windows, syncs=events,
                request_p99_us=ordered[(99*len(samples)-1)//100]/1000, requests=len(samples), wall_ns=elapsed, keys_s=round(len(rows) * 1e9 / elapsed, 1),
                request_p50_us=ordered[(len(samples)-1)//2] / 1000, request_max_us=ordered[-1] / 1000)


def load(arm, root):
    path = root / "sdk/python/emda_db.py"
    spec = importlib.util.spec_from_file_location(f"emda_{arm}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main():
    binaries = dict(zip("AB", (Path(p).resolve(strict=True) for p in sys.argv[1:]), strict=True))
    sdks = {"A": load("A", Path("old")), "B": load("B", Path.cwd())}
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        drill.generate_self_signed_tls(base / "tls", [])
        rows = [(f"k{i:07}", hashlib.shake_256(i.to_bytes(8, "big")).digest(4096))
                for i in range(16384)]
        for i, order in enumerate(("ABba", "BaAb", "abBA", "bAaB") * 2):
            for case in order:
                arm = case.upper()
                root = drill.make_private_dir(base / str(len(results)))
                data = trial(binaries[arm], sdks[arm], "economy", rows, 16, base / "tls/cert.pem",
                             root, case.isupper())
                results.append(dict(pair=i, case=case, **data))
                shutil.rmtree(root)
                print(i, case, data["keys_s"], data["request_p99_us"], len(data["syncs"]), file=sys.stderr)
    print(json.dumps(dict(servers={arm: hashlib.sha256(p.read_bytes()).hexdigest()
                                  for arm, p in binaries.items()},
                          sdk_sha256={arm: hashlib.sha256(Path(sdk.__file__).read_bytes()).hexdigest()
                                      for arm, sdk in sdks.items()},
                          python=platform.python_version(), tls=ssl.OPENSSL_VERSION, results=results), indent=2))


if __name__ == "__main__":
    main()
