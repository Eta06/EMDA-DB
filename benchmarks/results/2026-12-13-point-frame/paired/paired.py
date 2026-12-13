"""Run only with the disposable probe.patch build, from a repository root."""
from contextlib import ExitStack
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import secrets
import ssl
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path.cwd()))
from scripts import upgrade_drill as drill


def measure(client, width, count, order):
    values = [(f"key-{width}-{i}", bytes([i, 255-i]) * (width // 2)) for i in range(8)]
    samples = {"old": [], "new": []}
    with client.open_session() as session:
        for key, value in values:
            session.kv_put(key, value)
        # Each quartet uses one key. Warmups are also a multiple of four.
        for i in range(count + 128):
            key, value = values[(i // 4) % 8]
            start = time.perf_counter_ns()
            result = session.kv_get(key)
            elapsed = time.perf_counter_ns() - start
            if result != value:
                raise RuntimeError("incorrect value")
            if i >= 128:
                samples[order[i % 4]].append(elapsed)
    result = {}
    for arm, times in samples.items():
        if len(times) != count // 2:
            raise RuntimeError("unbalanced sample")
        times.sort()
        result[arm] = dict(n=len(times), p50_us=statistics.median(times) / 1000,
                           p99_us=times[math.ceil(0.99 * len(times))-1] / 1000,
                           max_us=times[-1] / 1000)
    return result


def trial(sdk, binary, index):
    order = ["old", "new", "new", "old"] if index % 2 == 0 else ["new", "old", "old", "new"]
    os.environ["PROBE_FIRST"] = order[0]
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        root = Path(tmp)
        drill.generate_self_signed_tls(root / "tls", [])
        ca = root / "tls/cert.pem"
        tokens = {name: secrets.token_hex(32) for name in ("ordinary", "economy")}
        profiles = [drill.build_project_spec(name, token, data_log_bytes=8 << 20,
                    economy_bytes=32 << 20 if name == "economy" else None)
                    for name, token in tokens.items()]
        config = drill.write_server_config(root / "config.json",
            data_root=drill.make_private_dir(root / "data"), tls_cert=ca,
            tls_key=root / "tls/key.pem", projects=profiles)
        _, port = drill.start_server(stack, binary, config, "paired", [])
        row = {"order": order}
        for name in reversed(tokens) if index % 4 >= 2 else tokens:
            client = drill.make_client(sdk, port=port, project=name, token=tokens[name], ca_file=ca)
            row[name] = {width: measure(client, width, n, order)
                         for width, n in [(64, 8000), (4096, 8000), (65536, 1024)]}
        return row


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve(strict=True)
    sdk = drill.load_sdk(Path.cwd())
    print(json.dumps(dict(server=hashlib.sha256(binary.read_bytes()).hexdigest(),
                          sdk=hashlib.sha256(Path(sdk.__file__).read_bytes()).hexdigest(),
                          host=platform.platform(), python=platform.python_version(),
                          openssl=ssl.OPENSSL_VERSION)), flush=True)
    for i in range(12):
        print(json.dumps(trial(sdk, binary, i)), flush=True)
