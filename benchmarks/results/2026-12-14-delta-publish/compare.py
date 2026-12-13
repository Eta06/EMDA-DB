"""Linux server process CPU and TLS request times. Adapted from kv_atomic_tls."""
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
    with ExitStack() as stack:
        proc, session = connect(stack)
        session.kv_put("warm", b"warm")
        clock = ctypes.c_int()
        if ctypes.CDLL(None).clock_getcpuclockid(proc.pid, ctypes.byref(clock)) != 0:
            raise RuntimeError("process CPU clock unavailable")
        cpu = time.clock_gettime_ns(clock.value)
        driver = time.process_time_ns()
        start = perf_counter_ns()
        for index, chunk in enumerate(chunks, 1):
            if index == 1017:
                publish_start = time.clock_gettime_ns(clock.value)
            before = perf_counter_ns()
            session.kv_put_many(chunk)
            samples.append(perf_counter_ns() - before)
            if index == 1017:
                publish_cpu = time.clock_gettime_ns(clock.value) - publish_start
                runs = list(root.rglob("*.emda-run"))
                if len(runs) != 1:
                    raise ValueError("expected one published run")
            elif index == 1016 and list(root.rglob("*.emda-run")):
                raise ValueError("unexpected earlier publication")
        elapsed = perf_counter_ns() - start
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
    ordered = sorted(samples)
    return dict(profile=profile, width=width, bytes_per_value=len(rows[0][1]), verified=len(rows),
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


def main():
    binaries = dict(zip("AB", (Path(p).resolve(strict=True) for p in sys.argv[1:]), strict=True))
    sdks = {arm:load(arm, Path.cwd()) for arm in "AB"}
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        drill.generate_self_signed_tls(base / "tls", [])
        for size in (4096,):
            rows = [(f"k{i:07}", hashlib.shake_256(i.to_bytes(8, "big")).digest(size))
                    for i in range(16384)]
            for i in range(8):
                for profile in ("economy",):
                    for arm in ("AB" if i % 4 in (0, 3) else "BA"):
                        root = drill.make_private_dir(base / str(len(results)))
                        data = trial(binaries[arm], sdks[arm], profile, rows, 16, base / "tls/cert.pem", root)
                        results.append(dict(pair=i, arm=arm, **data))
                        shutil.rmtree(root)
                        print(size, i, profile, arm, data["keys_s"], data["commit_ns"][1016]//1000, data["publish_cpu"]//1000, file=sys.stderr)
    print(json.dumps(dict(servers={arm: hashlib.sha256(p.read_bytes()).hexdigest()
                                  for arm, p in binaries.items()},
                          sdk_sha256={arm: hashlib.sha256(Path(sdk.__file__).read_bytes()).hexdigest()
                                      for arm, sdk in sdks.items()},
                          python=platform.python_version(), tls=ssl.OPENSSL_VERSION, results=results), indent=2))


if __name__ == "__main__":
    main()
