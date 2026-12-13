"""On an isolated Linux workspace with the two pinned Docker images locally available."""
import hashlib
import json
from pathlib import Path
import subprocess
import pages

root = Path.cwd()
order = ["base", "new", "new", "base"]
builds = {a: hashlib.sha256((root / a).read_bytes()).hexdigest() for a in ("base", "new")}
if len(set(builds.values())) != 2 or pages.mmap.PAGESIZE != 4096:
    raise ValueError("need distinct builds and 4 KiB pages")

def phase(arm, folder, op, count, limit=64):
    output = subprocess.check_output([
        "docker", "run", "--rm", "--pull=never", "--network=none", "--cpus=2",
        f"--memory={limit}m", f"--memory-swap={limit}m",
        "-v", f"{folder}:/data", "-v", f"{root / arm}:/probe:ro", pages.IMAGE,
        "sh", "-ec", '"/probe" economy-point /data "$1" "$2"; cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.events',
        "sh", str(count), op], text=True)
    line, peak, *events = output.splitlines()
    stats = dict((k, int(v)) for k, v in (pair.split() for pair in events))
    if stats["oom"] or stats["oom_kill"] or int(peak) > limit << 20:
        raise ValueError(stats)
    print(json.dumps(dict(arm=arm, sha256=builds[arm], phase=op, output=line,
                          peak=int(peak), limit_mib=limit, events=stats)), flush=True)

big = root / "data" / "economy-point"
big.mkdir(parents=True)
for op in ("prepare", "reclaim"):
    phase("base", big, op, 1000000, 768)
for arm in order:
    pages.PROBE = root / arm
    for op in ("scan", "read-stream"):
        result = pages.run("economy-point", 64, op)
        print(json.dumps(dict(arm=arm, sha256=builds[arm], phase=op, result=result)), flush=True)
for trial, arm in enumerate(order):
    folder = root / f"small-{trial}"
    folder.mkdir()
    for op in ("prepare", "reclaim"):
        phase("base", folder, op, 100000)
    for op in ("maint", "verify-maint", "reclaim", "verify-maint"):
        phase(arm, folder, op, 100000)
    phase("new" if arm == "base" else "base", folder, "verify-maint", 100000)
