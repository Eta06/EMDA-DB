"""Run inside a private Linux lab alongside run.py, client.py and pages.py."""
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import pages
from run import ROOT, SOURCE, CLIENT, config, counters, docker, require

# All directed transitions occur once within these four sequences.
ORDER = "ABDC" "BCAD" "CDBA" "DACB"
POLICY = {"A": (2, None), "B": (2, 60), "C": (1, 60), "D": (1, None), "E": (1, 60)}
MIB = 1 << 20
IMAGE = ROOT / "seed"


def group_for(cid, pid):
    require(re.fullmatch("[a-f0-9]{64}", cid) and pid > 1, "bad container identity")
    relative = f"/system.slice/docker-{cid}.scope"
    require(Path(f"/proc/{pid}/cgroup").read_text().strip() == "0::" + relative,
            "requires Docker with a private systemd cgroup v2 scope")
    group = Path("/sys/fs/cgroup" + relative)
    require(str(pid) in (group / "cgroup.procs").read_text().split(), "PID not in test scope")
    return group


def policy(group, arm):
    cores, high = POLICY[arm]
    quota, period = map(int, (group / "cpu.max").read_text().split())
    require(quota == cores * period, "CPU limit")
    require(int((group / "memory.max").read_text()) == 64 * MIB, "memory limit")
    require(int((group / "memory.swap.max").read_text()) == 0, "swap limit")
    setting = group / "memory.high"
    require(setting.read_text().strip() == "max", "unexpected inherited high setting")
    if high:
        setting.write_text(str(high * MIB))
    expected = str(high * MIB) if high else "max"
    require(setting.read_text().strip() == expected, "memory.high")
    return dict(quota=quota, period=period, high=expected)


def fields(path):
    return dict(line.split() for line in path.read_text().splitlines())


def sample(group, done):
    rows = []
    while True:
        mem = fields(group / "memory.stat")
        events = fields(group / "memory.events")
        cpu = fields(group / "cpu.stat")
        rows.append([time.monotonic_ns(), int(mem["anon"]), int(mem["file"]), int(mem["kernel"]),
                     int(events["high"]), int(events["max"]), int(cpu["nr_throttled"]),
                     int(cpu["throttled_usec"]), int(cpu["usage_usec"])])
        if done.wait(.01):
            return rows


def client(cid, lab, port, readers):
    name = "points-" + cid[:16]
    try:
        raw = docker("run", "--rm", "--pull=never", "--name", name,
                     "--network=container:" + cid, "-v", f"{lab / 'client'}:/client:ro", CLIENT,
                     "python", "-B", "/client/client.py", port, str(readers))
        return json.loads(raw)
    except subprocess.TimeoutExpired:
        docker("rm", "-f", name)
        raise


def execute(lab, arm, readers):
    gate = lab / "ready"
    gate.unlink(missing_ok=True)
    cpu = (["--cpu-period=10000", "--cpu-quota=10000"] if arm == "E" else
           [f"--cpus={POLICY[arm][0]}"])
    cid = docker("run", "-d", "--pull=never", "--network=none", *cpu,
                 "--memory=64m", "--memory-swap=64m", "--pids-limit=48", "--ulimit=nofile=512:512",
                 "-e", "MALLOC_ARENA_MAX=2", "-v", f"{lab}:/lab", "-v", f"{IMAGE}:/server:ro",
                 pages.IMAGE, "sh", "-ec", "until test -e /lab/ready; do sleep .05; done; "
                 "exec /server --single-project /lab/server.json")
    try:
        pid = int(docker("inspect", "-f", "{{.State.Pid}}", cid))
        group = group_for(cid, pid)
        limits = policy(group, arm)
        gate.touch()
        deadline = time.monotonic() + 25
        while True:
            ready = [s for s in docker("logs", cid).splitlines() if s.startswith("READY 127.0.0.1:")]
            if ready:
                break
            require(docker("inspect", "-f", "{{.State.Running}}", cid) == "true"
                    and time.monotonic() < deadline, "server startup failed")
            time.sleep(.05)
        done = threading.Event()
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            samples = pool.submit(sample, group, done)
            try:
                result = client(cid, lab, ready[0].split(":")[-1], readers)
            finally:
                done.set()
        trace = samples.result()
        origin = result.pop("zero_ns") if readers else trace[0][0]
        for row in trace:
            row[0] -= origin
        counts = counters(pid)
        counts.update(limits=limits, samples=trace)
        require(counts["oom"] == counts["oom_kill"] == 0, "OOM")
        docker("stop", "-t", "20", cid)
        require(docker("inspect", "-f", "{{.State.ExitCode}} {{.State.OOMKilled}}", cid)
                == "0 false", "unclean exit")
        logs = subprocess.check_output(["docker", "logs", cid], stderr=subprocess.STDOUT,
                                       text=True, timeout=15)
        stats, = [json.loads(line.split(" ", 1)[1]) for line in logs.splitlines()
                  if line.startswith("ECONOMY_STATS ")]
        require(stats["grouped_records"] == (600 if readers else 0), "commit count")
        counts["economy"] = stats
        return result, counts
    finally:
        docker("rm", "-f", cid)


def trial(lab, arm):
    config(lab)
    code = lab / "client/client.py"
    source = code.read_text()
    require(source.count("return dict(elapsed_ns=") == 1, "unexpected client")
    code.write_text(source.replace("return dict(elapsed_ns=", "return dict(zero_ns=zero, elapsed_ns="))
    project = lab / "projects/points"
    project.mkdir(mode=0o700, parents=True)
    data = project / "data"
    shutil.copytree(SOURCE, data)
    for path in data.rglob("*"):
        if path.is_file():
            with path.open("rb") as f:
                os.fsync(f.fileno())
                os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    before = pages.residency(data)
    require(before and all(not v["resident"] for v in before.values()), "warm fixture")
    result, load = execute(lab, arm, 4)
    verified, restart = execute(lab, arm, 0)
    require(verified == {"reopened": 600}, "incomplete restart")
    return dict(arm=arm, limit=64, readers=4, before=before, load=load,
                restart=restart, **verified, **result)


if __name__ == "__main__":
    os.umask(0o077)
    modes = {"smoke": "C", "run": ORDER, "period": "CEECECCE"}
    require(len(sys.argv) == 2 and sys.argv[1] in modes, "expected smoke, run or period")
    for i, arm in enumerate(modes[sys.argv[1]]):
        digest = hashlib.sha256(IMAGE.read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            row = trial(Path(folder).resolve(), arm)
        row.update(trial=i, binary=digest)
        print(json.dumps(row, separators=(",", ":")), flush=True)
