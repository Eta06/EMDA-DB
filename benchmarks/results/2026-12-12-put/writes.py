"""Paired single-client PUTs on fresh stores, with full post-restart reads."""
from contextlib import ExitStack
from pathlib import Path
import hashlib
import json
import secrets
import sys
import tempfile
import time

import upgrade_drill as drill
from trial import participant

CASES = [(64, 512), (1024, 512), (16384, 256), (65536, 160)]


def measure(build, label, pair):
    binary, sdk, sha = build
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        ca, key = drill.generate_self_signed_tls(root / "tls", [])
        token = {p: secrets.token_hex(32) for p in ("ordinary", "economy")}
        projects = [drill.build_project_spec("ordinary", token["ordinary"]),
                    drill.build_project_spec("economy", token["economy"], economy_bytes=128 << 20)]
        for project in projects:
            project.update(max_live_keys_per_store=4096, data_log_bytes=64 << 20)
        config = drill.write_server_config(root / "config.json",
            data_root=drill.make_private_dir(root / "data"), tls_cert=ca, tls_key=key, projects=projects)
        rows = []
        for verify in (False, True):
            with ExitStack() as stack:
                _, port = drill.start_server(stack, binary, config, label, [])
                for profile in token:
                    client = drill.make_client(sdk, port=port, project=profile, token=token[profile], ca_file=ca)
                    for size, count in CASES:
                        values = [(f"{profile}/{size}/{i}", hashlib.shake_256(f"{size}/{i}".encode()).digest(size))
                                  for i in range(-16, count)]
                        with client.open_session() as c:
                            if verify:
                                for name, value in values:
                                    if c.kv_get(name) != value:
                                        raise RuntimeError(f"restart mismatch {name}")
                                continue
                            for name, value in values[:16]:
                                c.kv_put(name, value)
                            timed = values[16:]
                            times = []
                            cpu = time.process_time_ns()
                            begin = time.monotonic_ns()
                            for name, value in timed:
                                start = time.monotonic_ns()
                                c.kv_put(name, value)
                                times.append(time.monotonic_ns() - start)
                            wall = time.monotonic_ns() - begin
                            cpu = time.process_time_ns() - cpu
                            times.sort()
                            rows.append(dict(profile=profile, size=size, count=count, label=label,
                                pair=pair, binary=sha, wall_ns=wall, driver_cpu_ns=cpu,
                                p50_ns=times[(count-1)//2], p99_ns=times[(99*count-1)//100],
                                max_ns=times[-1]))
        for row in rows:
            print(json.dumps(row), flush=True)


if __name__ == "__main__":
    builds = {label: participant(path, label)
              for label, path in zip(("old", "new"), sys.argv[1:], strict=True)}
    if builds["old"][2] == builds["new"][2]:
        raise ValueError("expected different server builds")
    for pair in range(8):
        for label in (["old", "new"] if pair % 2 == 0 else ["new", "old"]):
            measure(builds[label], label, pair)
