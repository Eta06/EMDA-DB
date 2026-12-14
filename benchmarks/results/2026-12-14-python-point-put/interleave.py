"""Two persistent SDK sessions on one server, alternating first writer."""
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import secrets
import tempfile
import time

import upgrade_drill as drill
from trial import participant


def run():
    builds = {k: participant(Path(__file__).parent / k, k) for k in "AB"}
    binary, _, sha = builds["A"]
    if sha != builds["B"][2]:
        raise ValueError("expected one server build")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ca, key = drill.generate_self_signed_tls(root / "tls", [])
        tokens = {p: secrets.token_hex(32) for p in ("ordinary", "economy")}
        projects = [drill.build_project_spec(p, token, data_log_bytes=128 << 20,
                    economy_bytes=256 << 20 if p == "economy" else None)
                    for p, token in tokens.items()]
        for project in projects:
            project["max_live_keys_per_store"] = 8192
        config = drill.write_server_config(root / "config.json",
            data_root=drill.make_private_dir(root / "data"), tls_cert=ca, tls_key=key,
            projects=projects)
        rows = []
        for verify in (False, True):
            with ExitStack() as stack:
                _, port = drill.start_server(stack, binary, config, "paired", [])
                for profile, token in tokens.items():
                    sessions = {}
                    for arm, (_, sdk, _) in builds.items():
                        client = drill.make_client(sdk, port=port, project=profile,
                                                   token=token, ca_file=ca)
                        sessions[arm] = stack.enter_context(client.open_session())
                    for size in (64, 1024, 16384, 65536):
                        for i in range(-16, 512):
                            for arm in ("AB" if i % 2 == 0 else "BA"):
                                name = f"{profile}/{size}/{i}/{arm}"
                                value = hashlib.shake_256(name.encode()).digest(size)
                                session = sessions[arm]
                                if verify:
                                    if session.kv_get(name) != value:
                                        raise ValueError(name)
                                    continue
                                start = time.monotonic_ns()
                                cpu = time.process_time_ns()
                                session.kv_put(name, value)
                                elapsed = time.process_time_ns() - cpu
                                wall = time.monotonic_ns() - start
                                if i >= 0:
                                    rows.append([profile, size, i, arm, elapsed, wall])
        print(json.dumps(dict(binary=sha, rows=rows)))


if __name__ == "__main__":
    run()
