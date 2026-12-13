"""Paired loopback TLS checks of two emda-server builds on fresh private stores."""
import argparse
from contextlib import ExitStack
import hashlib
import importlib.util
import json
from pathlib import Path
import platform
import secrets
import ssl
import statistics
import tempfile
import time

from scripts import upgrade_drill as drill
from scripts.benchmarks.macos_process_resources import ProcessResources

ROOT = Path(__file__).resolve().parents[2]


def measure(session, width, repetitions, server_pid, resources):
    # Keep the operation sequence independent of the process, build and profile.
    values = {f"k-{width}-{i}": bytes([i, 255 - i]) * (width // 2) for i in range(8)}
    for key, value in values.items():
        session.kv_put(key, value)
    for key, value in values.items():
        if session.kv_get(key) != value:
            raise ValueError("preflight mismatch")
    latencies = []
    before = resources.snapshot(server_pid) if resources else None
    for _ in range(repetitions):
        for key, value in values.items():
            start = time.perf_counter_ns()
            received = session.kv_get(key)
            latencies.append(time.perf_counter_ns() - start)
            if received != value:
                raise ValueError("read mismatch")
    extra = {}
    if resources:
        after = resources.snapshot(server_pid)
        for key in ("user_ns", "system_ns"):
            extra["server_" + key] = after[key] - before[key]
        extra["server_cpu_us_per_get"] = sum(extra.values()) / (1000 * len(latencies))
    latencies.sort()
    return dict(value_bytes=width, checked=len(latencies),
                p50_us=statistics.median(latencies) / 1000,
                p99_us=latencies[(99 * len(latencies) - 1) // 100] / 1000,
                max_us=latencies[-1] / 1000, **extra)


def run(binary, sdk, reverse):
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        root = Path(tmp)
        drill.generate_self_signed_tls(root / "tls", [])
        ca = root / "tls/cert.pem"
        tokens = {profile: secrets.token_hex(32) for profile in ("ordinary", "economy")}
        profiles = [drill.build_project_spec(name, token, data_log_bytes=8 << 20,
                    economy_bytes=32 << 20 if name == "economy" else None)
                    for name, token in tokens.items()]
        config = drill.write_server_config(root / "config.json",
            data_root=drill.make_private_dir(root / "data"), tls_cert=ca,
            tls_key=root / "tls/key.pem", projects=profiles)
        resources = ProcessResources() if platform.system() == "Darwin" else None
        server, port = drill.start_server(stack, binary, config, "wire", [])
        results = {}
        for name in reversed(tokens) if reverse else tokens:
            client = drill.make_client(sdk, port=port, project=name, token=tokens[name], ca_file=ca)
            with client.open_session() as session:
                results[name] = [measure(session, size, n, server.pid, resources)
                                 for size, n in [(64, 256), (4096, 128), (65536, 96)]]
        return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--before-sdk", type=Path, help="trusted local emda_db.py for an SDK-only comparison")
    args = parser.parse_args()
    binaries = {"before": args.before.resolve(strict=True), "after": args.after.resolve(strict=True)}
    hashes = {k: hashlib.sha256(v.read_bytes()).hexdigest() for k, v in binaries.items()}
    sdk = drill.load_sdk(ROOT)
    sdks = {"before": sdk, "after": sdk}
    if args.before_sdk:
        if hashes["before"] != hashes["after"]:
            parser.error("SDK comparison requires the same server")
        spec = importlib.util.spec_from_file_location("previous_sdk", args.before_sdk)
        sdks["before"] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sdks["before"])
    elif hashes["before"] == hashes["after"]:
        parser.error("identical executables")
    sdk_hashes = {k: hashlib.sha256(Path(v.__file__).read_bytes()).hexdigest() for k, v in sdks.items()}
    if args.before_sdk and sdk_hashes["before"] == sdk_hashes["after"]:
        parser.error("identical SDKs")
    pairs = []
    for pair in range(4):
        order = reversed(binaries) if pair % 2 else binaries
        pairs.append({k: run(binaries[k], sdks[k], pair >= 2) for k in order})
    print(json.dumps(dict(sha256=hashes, sdk_sha256=sdk_hashes, host=platform.platform(), tls=ssl.OPENSSL_VERSION,
                          python=platform.python_version(), pairs=pairs), indent=2))


if __name__ == "__main__":
    main()
