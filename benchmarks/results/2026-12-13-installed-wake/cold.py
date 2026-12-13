"""Compare fresh SDK sessions before and after the first authenticated request."""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time

sys.path.insert(0, str(Path.cwd() / "scripts/benchmarks"))
import tls_route_cost as cost

binary = Path(os.environ["EMDA_SERVER"])
drill = cost.drill
sdk = drill.load_sdk(cost.pilot.ROOT)
hz = os.sysconf("SC_CLK_TCK")


def ticks(proc):
    fields = Path(f"/proc/{proc.pid}/stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[11]) + int(fields[12])


def trial(folder, sig, pause):
    identity, cert = cost.setup_identity("/usr/bin/openssl", folder, "worker", sig)
    token = secrets.token_hex(32)
    config = drill.write_server_config(folder / "config.json", data_root=drill.make_private_dir(folder / "data"),
        tls_cert=cert, tls_key=identity.key, projects=[drill.build_project_spec("pilot", token)])
    results = []
    with ExitStack() as stack:
        proc, port = drill.start_server(stack, binary, config, "worker", [])
        client = drill.make_client(sdk, port=port, project="pilot", token=token, ca_file=identity.root)
        if pause:
            time.sleep(pause / 1000)
        for _ in range(3):
            before = ticks(proc)
            start = time.perf_counter_ns()
            with client.open_session() as session:
                end = time.perf_counter_ns()
                after = ticks(proc)
                cost.pilot.tls_details(session._stream, sig)
                if session._stream.session_reused or session.kv_get("point") is not None:
                    raise RuntimeError("unexpected session or state")
            results.append(dict(setup_us=(end - start)/1000, worker_ticks=after-before))
    return dict(sig=sig, pause_ms=pause, samples=results)


rows = []
for pause in (0, 100, 100, 0):
    for sig in (cost.P256, cost.ML, cost.ML, cost.P256):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            rows.append(trial(Path(tmp), sig, pause))
print(json.dumps(dict(hz=hz, server=hashlib.sha256(binary.read_bytes()).hexdigest(), trials=rows), indent=2))
