"""Measure launch through verified GET in a fresh process for every observation."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path.cwd() / "scripts/benchmarks"))
import tls_route_cost as cost

clock = time.perf_counter_ns
drill = cost.drill
sdk = drill.load_sdk(cost.pilot.ROOT)
arms = ["package", "control", "handler", "ready"]


def trial(arm, config, token, identity, sig):
    binary = Path("emda-server" if arm == "package" else "probe").resolve()
    env = dict(os.environ, EMDA_COST_PHASE=arm)
    start = clock()
    proc = subprocess.Popen([binary, config], env=env, umask=0o077,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    with proc:
        try:
            port = drill.wait_ready_port(proc)
            ready = clock()
            client = drill.make_client(sdk, port=port, project="pilot", token=token, ca_file=identity.root)
            times = []
            for _ in range(2):
                begin = clock()
                with client.open_session() as session:
                    connected = clock()
                    value = session.kv_get("point")
                    done = clock()
                    cost.pilot.tls_details(session._stream, sig)
                    if value is not None or session._stream.session_reused:
                        raise ValueError("unexpected state or resumed session")
                times.append(dict(setup=connected-begin, get=done-connected, total=done-start))
            if proc.poll() is not None:
                raise RuntimeError("early exit")
            proc.terminate()
            _, errors = proc.communicate(timeout=10)
            if proc.returncode:
                raise RuntimeError("unclean exit")
        finally:
            if proc.poll() is None:
                proc.kill()
    lines = [line.split() for line in errors.splitlines() if line.startswith("PROVIDER ")]
    first = second = None
    if arm in ("ready", "handler"):
        (_, name, a, b), = lines
        first, second = int(a), int(b)
        if name != arm or min(first, second) <= 0:
            raise ValueError("missing timing")
    elif lines:
        raise ValueError("probe called in control")
    return dict(arm=arm, signature=sig, ready=ready-start, first=first, second=second, sessions=times)


def main():
    for cycle in range(2):
        for sig in ([cost.P256, cost.ML] if not cycle else [cost.ML, cost.P256]):
            with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
                home = Path(tmp)
                identity, cert = cost.setup_identity("/usr/bin/openssl", home, "worker", sig)
                token = secrets.token_hex(32)
                config = drill.write_server_config(home / "config.json",
                    data_root=drill.make_private_dir(home / "data"), tls_cert=cert,
                    tls_key=identity.key, projects=[drill.build_project_spec("pilot", token)])
                trial("package", config, token, identity, sig)  # initialize empty storage
                for i in range(4):
                    for j in (0, 1, 3, 2):
                        print(json.dumps(trial(arms[(j+i) % 4], config, token, identity, sig)), flush=True)


if __name__ == "__main__":
    main()
