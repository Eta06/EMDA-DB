"""Compare two self-contained server and SDK builds via local TLS."""
from contextlib import ExitStack
import hashlib
import importlib.util
import json
from pathlib import Path
import secrets
import sys
import tempfile
import time

import upgrade_drill as drill


def participant(path, label):
    path = Path(path).resolve(strict=True)
    binary = path / "server"
    spec = importlib.util.spec_from_file_location(label, path / "sdk/python/emda_db.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return (binary, module, hashlib.sha256(binary.read_bytes()).hexdigest())


def measure(config, ca, token, label, build, pair):
    binary, sdk, sha = build
    with ExitStack() as stack:
        _, port = drill.start_server(stack, binary, config, "read", [])
        for profile in ("ordinary", "economy"):
            client = drill.make_client(sdk, port=port, project=profile, token=token[profile], ca_file=ca)
            for size, count in [(64, 4096), (1024, 4096), (16384, 1024), (65536, 512)]:
                key = str(size)
                value = bytes((i * 173) % 256 for i in range(size))
                with client.open_session() as c:
                    if pair == 0 and label == "old":
                        c.kv_put(key, value)
                    for _ in range(64):
                        if c.kv_get(key) != value:
                            raise RuntimeError("warmup mismatch")
                    times = []
                    start_cpu = time.process_time_ns()
                    begin = time.monotonic_ns()
                    for _ in range(count):
                        start = time.monotonic_ns()
                        reply = c.kv_get(key)
                        times.append(time.monotonic_ns() - start)
                        if reply != value:
                            raise RuntimeError("value mismatch")
                    elapsed = time.monotonic_ns() - begin
                    cpu = time.process_time_ns() - start_cpu
                times.sort()
                print(json.dumps(dict(profile=profile, size=size, count=count,
                    label=label, pair=pair, binary=sha, wall_ns=elapsed,
                    driver_cpu_ns=cpu, p50_ns=times[(count-1)//2],
                    p99_ns=times[(99*count-1)//100], max_ns=times[-1])), flush=True)


def main():
    builds = {label: participant(path, label)
              for label, path in zip(("old", "new"), sys.argv[1:], strict=True)}
    if builds["old"][2] == builds["new"][2]:
        raise ValueError("expected different server builds")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        ca, key = drill.generate_self_signed_tls(root / "tls", [])
        token = {p: secrets.token_hex(32) for p in ("ordinary", "economy")}
        projects = [drill.build_project_spec("ordinary", token["ordinary"]),
                    drill.build_project_spec("economy", token["economy"], economy_bytes=16 << 20)]
        config = drill.write_server_config(root / "config.json",
            data_root=drill.make_private_dir(root / "data"), tls_cert=ca, tls_key=key, projects=projects)
        for pair in range(8):
            for label in (["old", "new"] if pair % 2 == 0 else ["new", "old"]):
                measure(config, ca, token, label, builds[label], pair)


if __name__ == "__main__":
    main()
