"""Linux server process CPU and TLS request times. Adapted from kv_atomic_tls."""
import ctypes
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
from time import perf_counter_ns

from scripts import upgrade_drill as drill


def trial(binary, sdk, profile, rows, width, ca, root):
    token = secrets.token_hex(32)
    spec = drill.build_project_spec(profile, token, data_log_bytes=16 << 20,
                                    economy_bytes=32 << 20 if profile == "economy" else None)
    spec["max_live_keys_per_store"] = len(rows) + 64
    config = drill.write_server_config(root / "config.json", data_root=drill.make_private_dir(root / "data"),
                                       tls_cert=ca, tls_key=ca.parent / "key.pem", projects=[spec])

    def connect(stack):
        proc, port = drill.start_server(stack, binary, config, "atomic", [])
        client = drill.make_client(sdk, port=port, project=profile, token=token, ca_file=ca)
        return proc, stack.enter_context(client.open_session())

    chunks = [rows[i:i + width] for i in range(0, len(rows), width)]
    samples = []
    with ExitStack() as stack:
        proc, session = connect(stack)
        session.kv_put("warm", b"warm")
        clock = ctypes.c_int()
        if ctypes.CDLL(None).clock_getcpuclockid(proc.pid, ctypes.byref(clock)) != 0:
            raise RuntimeError("process CPU clock unavailable")
        cpu = time.clock_gettime_ns(clock.value)
        start = perf_counter_ns()
        for chunk in chunks:
            before = perf_counter_ns()
            if width == 1:
                session.kv_put(*chunk[0])
            else:
                session.kv_put_many(chunk)
            samples.append(perf_counter_ns() - before)
        elapsed = perf_counter_ns() - start
        cpu = time.clock_gettime_ns(clock.value) - cpu
    with ExitStack() as stack:
        proc, session = connect(stack)
        for i in range(0, len(rows), 16):
            keys, values = zip(*rows[i:i + 16])
            if session.kv_get_many(list(keys)) != list(values):
                raise ValueError(f"reopen mismatch at {profile} group {i}")
    samples.sort()
    return dict(profile=profile, width=width, bytes_per_value=len(rows[0][1]), verified=len(rows),
                cpu_ns=cpu, request_p99_us=samples[(99*len(samples)-1)//100]/1000, requests=len(samples), wall_ns=elapsed, keys_s=round(len(rows) * 1e9 / elapsed, 1),
                request_p50_us=samples[(len(samples)-1)//2] / 1000, request_max_us=samples[-1] / 1000)


def main():
    binaries = dict(zip("AB", (Path(p).resolve(strict=True) for p in sys.argv[1:]), strict=True))
    sdk = drill.load_sdk(Path.cwd())
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        drill.generate_self_signed_tls(base / "tls", [])
        for size in (4096, 64):
            rows = [(f"k{i:07}", hashlib.shake_256(i.to_bytes(8, "big")).digest(size))
                    for i in range(2048)]
            for i in range(8):
                for profile in (("ordinary", "economy") if i % 2 == 0 else ("economy", "ordinary")):
                    for arm in ("AB" if i % 4 in (0, 3) else "BA"):
                        root = drill.make_private_dir(base / str(len(results)))
                        data = trial(binaries[arm], sdk, profile, rows, 16, base / "tls/cert.pem", root)
                        results.append(dict(pair=i, arm=arm, **data))
                        print(size, i, profile, arm, data["keys_s"], file=sys.stderr)
    print(json.dumps(dict(servers={arm: hashlib.sha256(p.read_bytes()).hexdigest()
                                  for arm, p in binaries.items()},
                          sdk_sha256=hashlib.sha256(Path(sdk.__file__).read_bytes()).hexdigest(),
                          python=platform.python_version(), tls=ssl.OPENSSL_VERSION, results=results), indent=2))


if __name__ == "__main__":
    main()
