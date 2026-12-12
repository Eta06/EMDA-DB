#!/usr/bin/env python3.15
"""Direct loopback TLS setup and first verified GET after storage idle on macOS."""

import argparse
import ctypes
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import secrets
import ssl
import statistics
import sys
import tempfile
import time

import tls_identity_pilot as pilot
from macos_process_resources import ProcessResources

drill = pilot.drill
P256 = "ecdsa_secp256r1_sha256"
ML = "mldsa65"


def trial(binary, sdk, directory, identity, sig, profile, count):
    ca, cert, key = identity
    token = secrets.token_hex(32)
    spec = drill.build_project_spec(
        "pilot", token, economy_bytes=16 << 20 if profile == "economy" else None)
    spec["idle_timeout_ms"] = 250
    cfg = drill.write_server_config(directory / "config.json",
                                    data_root=drill.make_private_dir(directory / "data"),
                                    tls_cert=cert, tls_key=key, projects=[spec])
    meter = ProcessResources()
    with ExitStack() as stack:
        process, port = drill.start_server(stack, binary, cfg, "pilot", [])
        client = drill.make_client(sdk, port=port, project="pilot", token=token, ca_file=ca)
        expected = bytes(range(64))
        with client.open_session() as control:
            pilot.tls_details(control._stream, sig)
            control.kv_put("point", expected)
            samples = []
            for _ in range(count):
                deadline = time.monotonic() + 5
                while control.project_status()["storage"] != "closed":
                    if time.monotonic() >= deadline:
                        raise RuntimeError("idle close timed out")
                    time.sleep(0.025)
                idle = meter.snapshot(process.pid)
                start = time.perf_counter_ns()
                with client.open_session() as session:
                    ready = time.perf_counter_ns()
                    value = session.kv_get("point")
                    awake = time.perf_counter_ns()
                    second = session.kv_get("point")
                    done = time.perf_counter_ns()
                    pilot.tls_details(session._stream, sig)
                    if session._stream.session_reused or value != expected or second != expected:
                        raise RuntimeError("session reuse or wrong value")
                    if control.project_status()["storage"] != "open":
                        raise RuntimeError("storage not open after GET")
                    active = meter.snapshot(process.pid)
                samples.append(dict(connect_us=(ready-start)/1000, wake_get_us=(awake-ready)/1000,
                                    total_us=(awake-start)/1000, warm_get_us=(done-awake)/1000,
                                    idle_rss=idle["resident_sum_bytes"],
                                    open_rss=active["resident_sum_bytes"],
                                    open_footprint=active["physical_footprint_sum_bytes"]))
        # Darwin sys/resource.h, rusage_info_v4: UUID plus 35 uint64_t fields.
        # Record the worker's lifetime high water before orderly shutdown.
        usage = (ctypes.c_uint64 * 37)()
        if meter.lib.proc_pid_rusage(process.pid, 4, usage) != 0:
            raise OSError(ctypes.get_errno(), "worker rusage_info_v4 unavailable")
        peak = usage[30]  # ri_lifetime_max_phys_footprint
        if not peak or peak < usage[9]:
            raise RuntimeError("invalid worker high water mark")
    return dict(profile=profile, signature=sig, peak_footprint=peak, samples=samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openssl", type=Path, default=Path("/opt/homebrew/opt/openssl/bin/openssl"))
    parser.add_argument("--samples", type=int, default=16)
    args = parser.parse_args()
    if not 1 <= args.samples <= 256:
        parser.error("samples must be in 1..256")
    binary = Path(os.environ["EMDA_SERVER"]).resolve(strict=True)
    sdk = drill.load_sdk(pilot.ROOT)
    with tempfile.TemporaryDirectory(prefix="emda-tls-cost-") as scratch:
        root = Path(scratch).resolve()
        config = root / "cert.cnf"
        config.write_text(pilot.CERT_CONFIG)
        trials = []
        for profile in ("ordinary", "economy"):
            for sig in (P256, ML, ML, P256):
                directory = drill.make_private_dir(root / str(len(trials)))
                identity = pilot.issue_identity(args.openssl, config, directory,
                                                pilot.P256 if sig == P256 else pilot.ML_DSA)
                trials.append(trial(binary, sdk, directory, identity, sig, profile, args.samples))
    with binary.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    groups = {}
    for item in trials:
        name = item["profile"] + "/" + item["signature"]
        groups.setdefault(name, []).extend(item["samples"])
    summary = {name: {k: statistics.median(s[k] for s in rows) for k in rows[0]}
               for name, rows in groups.items()}
    print(json.dumps(dict(server_sha256=digest, python=sys.version.split()[0],
                          openssl=ssl.OPENSSL_VERSION, median=summary, trials=trials), indent=2))


if __name__ == "__main__":
    main()
