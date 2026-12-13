"""Linux-only matched 64-byte GET trials, in a private two-CPU container."""
from contextlib import ExitStack
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import platform
import secrets
import ssl
from statistics import median
import sys
import tempfile
import time

sys.path.insert(0, str(Path.cwd()))
from scripts import upgrade_drill as drill

SDK = drill.load_sdk(Path.cwd())
BIN = {name: Path("/lab") / name for name in ("before", "after")}
CPUS = sorted(os.sched_getaffinity(0))
PROFILES = ["ordinary", "economy"]
VALUES = [(f"k-64-{i}", bytes([i, 255 - i]) * 32) for i in range(8)]


def serve(stack, root, arm, cpu, cert, tokens):
    profiles = [drill.build_project_spec(
        name, token, data_log_bytes=8 << 20, economy_bytes=32 << 20 if name == "economy" else None
    ) for name, token in tokens.items()]
    config = drill.write_server_config(root / "config.json",
        data_root=drill.make_private_dir(root / "data"), tls_cert=cert,
        tls_key=cert.with_name("key.pem"), projects=profiles)
    os.sched_setaffinity(0, {cpu})
    try:
        proc, port = drill.start_server(stack, BIN[arm], config, arm, [])
    finally:
        os.sched_setaffinity(0, set(CPUS))
    if os.sched_getaffinity(proc.pid) != {cpu}:
        raise RuntimeError("server affinity")
    return port


def read(session, samples=None):
    for key, expected in VALUES:
        start = time.perf_counter_ns()
        value = session.kv_get(key)
        elapsed = time.perf_counter_ns() - start
        if value != expected:
            raise RuntimeError("value mismatch")
        if samples is not None:
            samples.append(elapsed)


def measure(ports, profile, token, cert, first):
    samples = [[], []]
    with ExitStack() as stack:
        sessions = []
        for port in ports:
            client = drill.make_client(SDK, port=port, project=profile, token=token, ca_file=cert)
            session = stack.enter_context(client.open_session())
            sessions.append(session)
            for key, value in VALUES:
                session.kv_put(key, value)
            for _ in range(32):
                read(session)
        # Alternate 128-request bursts in balanced quartets. Keep sessions
        # alive throughout and remain below the 8,192-request limit.
        for _ in range(24):
            for i in (first, 1-first, 1-first, first):
                for _ in range(16):
                    read(sessions[i], samples[i])
    return [dict(checked=len(s), p50=median(s)/1000,
                 p99=sorted(s)[math.ceil(.99*len(s))-1]/1000, max=max(s)/1000)
            for s in samples]


def trial(index, control):
    arms = ["before", "after"]
    if control:
        arms = [arms[index % 2]] * 2
    cpu, client = CPUS[::(-1 if index % 2 else 1)]
    first = (index // 2) % 2
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        root = Path(tmp)
        drill.generate_self_signed_tls(root / "tls", [])
        cert = root / "tls/cert.pem"
        tokens = {p: secrets.token_hex(32) for p in PROFILES}
        ports = [None, None]
        for i in (index % 2, 1-index % 2):
            ports[i] = serve(stack, drill.make_private_dir(root / str(i)), arms[i], cpu, cert, tokens)
        os.sched_setaffinity(0, {client})
        try:
            profiles = PROFILES[::-1] if index % 8 >= 4 else PROFILES
            result = {p: measure(ports, p, tokens[p], cert, first) for p in profiles}
        finally:
            os.sched_setaffinity(0, set(CPUS))
    return dict(index=index, arms=arms, first=first, server_cpu=cpu, client_cpu=client,
                profiles=result)


if __name__ == "__main__":
    if len(CPUS) != 2:
        raise RuntimeError("select two CPUs")
    print(json.dumps(dict(host=platform.platform(), python=platform.python_version(),
                          tls=ssl.OPENSSL_VERSION, sdk=sha256(Path(SDK.__file__).read_bytes()).hexdigest(),
                          builds={arm: sha256(path.read_bytes()).hexdigest() for arm, path in BIN.items()})),
          flush=True)
    for index in range(16):
        for control in (index % 2 == 0, index % 2 != 0):
            print(json.dumps(trial(index, control)), flush=True)
