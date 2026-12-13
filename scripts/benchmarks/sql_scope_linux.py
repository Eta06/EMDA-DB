"""Four SQL readers in a separate container from a 64 MiB Linux server."""
import argparse
from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import secrets
import sys
import time

from . import economy_sql_linux as linux
from . import sql_scope_load as load
from .economy_sql_linux import lab, require

MODULE = "scripts.benchmarks.sql_scope_linux"
REQUESTS = 3072


def client():
    sdk = load.drill.load_sdk(lab.ROOT)
    tokens = json.loads(os.environ.pop("BENCH_TOKEN"))
    cert = Path("/ca")
    probe = sdk.Client(host="127.0.0.1", port=7443, server_name="localhost",
                       project="ordinary", credential="operator", token=tokens["ordinary"]["operator"],
                       ca_file=str(cert), timeout=5)
    deadline = time.monotonic() + 15
    while True:
        try:
            probe.project_status()
            break
        except sdk.ConnectError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.1)
    with ExitStack() as stack:
        profiles = load.run_readers(stack, sdk, tokens, cert, 7443, REQUESTS,
                                    cpu_stat=Path("/run/server-cpu.stat"))
    print(json.dumps(dict(profiles=profiles)))


def validate(result, before, usage):
    metrics = linux.check_resources(before, usage)
    previous = before * 1000
    n = REQUESTS
    counts = {"operator": (n, 0, 0), "red": (n//2, n//2, 0),
              "blue": (n//2, n//2, 0), "denied": (0, 0, n)}
    require(set(result["profiles"]) == {"ordinary", "economy"}, "missing profile")
    for profile in load.PROFILES:
        cases = result["profiles"][profile]
        require(set(cases) == {"two", "three", "mixed"}, "incomplete workload")
        for case in load.CASES:
            cell = cases[case]
            start, end = cell["cpu_interval_ns"]
            require(previous <= start < end <= metrics["cpu_after_us"] * 1000
                    and end - start == cell["server_cpu_ns"], "invalid server CPU sample")
            previous = end
            expected = list(counts) if case == "mixed" else ["operator"] * 4
            require([lane["credential"] for lane in cell["lanes"]] == expected, "wrong readers")
            for lane in cell["lanes"]:
                require((lane["visible"], lane["hidden"], lane["forbidden"]) == counts[lane["credential"]],
                        "unexpected SQL result counts")
                require(0 < lane["p50_us"] <= lane["p99_us"] <= lane["max_us"] < math.inf,
                        "invalid latency")
            reads = n * (3 if case == "mixed" else 4)
            require(0 < cell["seconds"] < math.inf and
                    math.isclose(cell["reads_per_second"] * cell["seconds"], reads),
                    "wrong read rate")
    return metrics


def trial(binary, folder, pinned):
    server, _ = lab.setup_emda(folder, "economy", binary, runtime="python")
    config = folder / "config"
    obj = json.loads(config.read_text())
    tokens = {p: {n: secrets.token_hex(32) for n in load.CASES["mixed"][1]} for p in load.PROFILES}
    obj["projects"] = [load.project(p, tokens[p]) for p in load.PROFILES]
    config.write_text(json.dumps(obj))
    return linux.run_container(server, json.dumps(tokens), folder, MODULE, validate,
                               server_flags=["--cpuset-cpus=4,5"] if pinned else [],
                               client_flags=["--cpuset-cpus=0-3"] if pinned else [])


def main():
    if sys.argv[1:] == ["--client"]:
        client()
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--cycles", type=int, default=4)
    parser.add_argument("--pinned", action="store_true", help="server CPUs 4-5 and clients 0-3")
    args = parser.parse_args()
    if args.cycles < 1:
        parser.error("expected positive cycles")
    paths = {arm: getattr(args, arm).resolve(strict=True) for arm in ("baseline", "candidate")}
    inputs = {arm: dict(sha256=linux.digest(path), **lab.check_runtime(path, "python", linux.LIMITS))
              for arm, path in paths.items()}
    trials = []
    for arm in ("baseline", "candidate", "candidate", "baseline") * args.cycles:
        require(linux.digest(paths[arm]) == inputs[arm]["sha256"], "server binary changed")
        with lab.disk_scratch() as tmp:
            trials.append(dict(arm=arm, **trial(paths[arm], Path(tmp), args.pinned)))
    print(json.dumps(dict(inputs=inputs, pinned=args.pinned, cycles=args.cycles,
                          sdk_sha256=linux.digest(lab.ROOT / "sdk/python/emda_db.py"),
                          requests=REQUESTS, warmup=load.WARMUP, trials=trials), indent=2))


if __name__ == "__main__":
    main()
