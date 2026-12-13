"""Compare two local Linux server binaries with a separate TLS client and 64 MiB server."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time

from . import economy_sql_point as point
from .kv_competitors import docker_lab as lab

LIMITS = ["--cpus=2", "--memory=64m", "--memory-swap=64m"]
MODULE = "scripts.benchmarks.economy_sql_linux"
ROWS = 512


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def counters(text):
    return {k: int(v) for k, v in (line.split() for line in text.splitlines())}


class ServerCpu:
    """Read only the server's cgroup cpu.stat, mounted read-only in the client."""

    def __init__(self, path):
        self.path = path
        self.samples = []

    def snapshot(self, _pid):
        stat = counters(self.path.read_text())
        self.samples.append(stat["usage_usec"])
        return dict(user_ns=stat["user_usec"] * 1000, system_ns=stat["system_usec"] * 1000,
                    resident_sum_bytes=None, physical_footprint_sum_bytes=None)


def client():
    sdk = point.drill.load_sdk(lab.ROOT)
    connection = sdk.Client(host="127.0.0.1", port=7443, server_name="localhost",
                            project="kvbench-disposable-test", credential="owner",
                            token=os.environ["BENCH_TOKEN"], ca_file="/ca", timeout=15)
    deadline = time.monotonic() + 15
    while True:
        try:
            connection.project_status()
            break
        except sdk.ConnectError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.1)
    session = point.PersistentSession(sdk, connection)
    data = point.build_dataset(ROWS, point.DEFAULT_SEED)
    warm = point.build_schedule(ROWS, point.DEFAULT_WARMUP, point.DEFAULT_SEED, "warmup")
    reads = point.build_schedule(ROWS, point.DEFAULT_REQUESTS, point.DEFAULT_SEED, "measure")
    cpu = ServerCpu(Path("/run/server-cpu.stat"))
    try:
        point.seed_and_preflight(session, data)
        cells = {mode: point.measure_cell(session, 0, cpu, data, warm, reads, mode)
                 for mode in point.MODES}
        print(json.dumps(dict(cells=cells, cpu_samples_us=cpu.samples)))
    finally:
        session.close()


def cgroup(cid):
    pid = int(lab.docker("inspect", "-f", "{{.State.Pid}}", cid))
    require(pid > 0, "server exited before sampling")
    paths = [line[4:] for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines()
             if line.startswith("0::/")]
    require(len(paths) == 1 and paths[0] and ".." not in Path(paths[0]).parts,
            "expected a dedicated cgroup v2 server")
    root = Path("/sys/fs/cgroup")
    group = (root / paths[0]).resolve(strict=True)
    require(root in group.parents and (group / "cgroup.procs").read_text().split() == [str(pid)],
            "server does not have a private cgroup")
    return group


def read_limits(group):
    limits = {name: (group / name).read_text().strip()
              for name in ("memory.max", "memory.swap.max", "cpu.max")}
    quota, period = map(int, limits["cpu.max"].split())
    require(int(limits["memory.max"]) == 64 << 20 and limits["memory.swap.max"] == "0"
            and quota == 2 * period and period > 0, "unexpected server cgroup limits")
    return limits


def check_resources(before, usage):
    events = counters(usage["memory.events"])
    require(events["oom"] == events["oom_kill"] == events.get("oom_group_kill", 0) == 0,
            "server OOM event")
    peak = int(usage["memory.peak"])
    require(0 < peak <= 64 << 20, "invalid server memory peak")
    after = counters(usage["cpu.stat"])["usage_usec"]
    return dict(peak_bytes=peak, events=events, cpu_before_us=before, cpu_after_us=after)


def check_trial(result, before, usage):
    metrics = check_resources(before, usage)
    after = metrics["cpu_after_us"]
    samples = result["cpu_samples_us"]
    require(len(samples) == 2 * len(point.MODES) and before <= samples[0] and samples[-1] <= after
            and all(x <= y for x, y in zip(samples, samples[1:])), "invalid server CPU interval")
    for i, mode in enumerate(point.MODES):
        cell = result["cells"][mode]
        require(cell["mode"] == mode and cell["verified"] == cell["requests"] == point.DEFAULT_REQUESTS
                and cell["mismatches"] == 0 and cell["warmup"] == point.DEFAULT_WARMUP,
                "incomplete SQL verification")
        cpu = cell["server_cpu"]
        elapsed_us = samples[2 * i + 1] - samples[2 * i]
        require(elapsed_us > 0 and cpu["total_ms"] > 0 and
                abs(cpu["total_ms"] * 1000 - elapsed_us) <= max(1000, elapsed_us * 0.05),
                "server CPU counters disagree")
    return metrics


def trial(binary, folder):
    server, token = lab.setup_emda(folder, "economy", binary, runtime="python")
    config = folder / "config"
    obj = json.loads(config.read_text())
    obj["projects"][0].update(economy_sql=True, economy_data_bytes=point.ECONOMY_BYTES)
    config.write_text(json.dumps(obj))
    return run_container(server, token, folder, MODULE, check_trial)


def run_container(server, token, folder, module, validate, *, server_flags=(), client_flags=()):
    cid = lab.docker("run", "-d", "--pull=never", "--network=none", *LIMITS, *server_flags, *server)
    try:
        group = cgroup(cid)
        limits = read_limits(group)
        before = counters((group / "cpu.stat").read_text())["usage_usec"]
        result = json.loads(lab.docker(
            "run", "--rm", "--pull=never", "--network", f"container:{cid}", *client_flags,
            "-e", "BENCH_TOKEN", "-v", f"{folder}/cert:/ca:ro",
            "-v", f"{lab.ROOT}/scripts:/repo/scripts:ro",
            "-v", f"{lab.ROOT}/sdk/python:/repo/sdk/python:ro",
            "--mount", f"type=bind,source={group}/cpu.stat,target=/run/server-cpu.stat,readonly",
            "-w", "/repo", lab.PY, "python", "-B", "-m", module, "--client",
            env=dict(os.environ, BENCH_TOKEN=token)))
        require(group == cgroup(cid) and limits == read_limits(group), "server changed during trial")
        metrics = validate(result, before, lab.sample(cid))
        lab.docker("stop", "--time", "30", cid)
        require(lab.docker("inspect", "-f", "{{.State.ExitCode}} {{.State.OOMKilled}}", cid)
                == "0 false", "unclean server exit")
        return dict(**result, **metrics, limits=limits)
    finally:
        lab.docker("rm", "-fv", cid)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    if sys.argv[1:] == ["--client"]:
        client()
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--cycles", type=int, default=4)
    args = parser.parse_args()
    if args.cycles < 1:
        parser.error("expected positive cycles")
    paths = {arm: getattr(args, arm).resolve(strict=True) for arm in ("baseline", "candidate")}
    inputs = {arm: dict(sha256=digest(path), **lab.check_runtime(path, "python", LIMITS))
              for arm, path in paths.items()}
    trials = []
    for arm in ("baseline", "candidate", "candidate", "baseline") * args.cycles:
        require(digest(paths[arm]) == inputs[arm]["sha256"], "server binary changed")
        with lab.disk_scratch() as tmp:
            trials.append(dict(arm=arm, **trial(paths[arm], Path(tmp))))
    summary = point.summarize_arms(trials)
    print(json.dumps(dict(inputs=inputs, sdk_sha256=digest(lab.ROOT / "sdk/python/emda_db.py"),
                          rows=ROWS, seed=point.DEFAULT_SEED, trials=trials, summary=summary,
                          candidate_vs_baseline=point.compare_arms(summary)), indent=2))


if __name__ == "__main__":
    main()
