"""Paired publication timing on disposable stores in fresh 64 MiB cgroups."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

image = "debian@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e"
root = Path.cwd()
hashes = {p: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in ("base", "new", "prepare")}
if len(set(hashes.values())) != 3:
    raise ValueError("expected distinct executables")


def run(arm, folder, *args):
    command = [
        "docker", "run", "--rm", "--pull=never", "--cpus=2", "--memory=64m",
        "--memory-swap=64m", "--network=none", "-v", f"{root / arm}:/probe:ro",
        "-v", f"{folder}:/data", image, "sh", "-ec",
        '"/probe" "$@"; cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.events /sys/fs/cgroup/cpu.stat',
        "sh", *args,
    ]
    lines = subprocess.check_output(command, text=True).splitlines()
    # The setup probe is silent on success.
    output = "" if args[1] == "setup" else lines.pop(0)
    peak, *stats = lines
    counters = {name: int(value) for name, value in (s.split() for s in stats)}
    if not 0 < int(peak) <= 64 << 20 or any(counters[k] for k in ("oom", "oom_kill", "oom_group_kill")):
        raise ValueError((peak, counters))
    return dict(arm=arm, sha256=hashes[arm], output=output, peak=int(peak), counters=counters)


for keys in ("permuted", "shared"):
    with tempfile.TemporaryDirectory(dir=root) as temp:
        fixture = Path(temp) / "fixture"
        fixture.mkdir()
        for phase in ("prepare", "reclaim"):
            run("prepare", fixture, "economy-point", "/data", "100000", phase)
        run("base", fixture, "/data/store", "setup", keys)
        for arm in ["base", "new", "new", "base"] * 12:
            with tempfile.TemporaryDirectory(dir=root) as trial:
                data = Path(trial) / "fixture"
                shutil.copytree(fixture, data)
                row = run(arm, data, "/data/store", "check", keys)
                print(json.dumps(dict(keys=keys, **row)), flush=True)
