"""Run in a fresh Linux lab with bin/{before,after} and data/fixture."""
import hashlib
import json
import os
from pathlib import Path
import subprocess

lab = Path.cwd()
data = lab / "data"
assert lab.name.startswith("emda-inline-") and (data / "fixture").is_dir()
digest = hashlib.sha256()
for i in range(800_000):
    digest.update(i.to_bytes(16, "big") + i.to_bytes(8, "little") + b"\xa5" * 56)
for variant in ("before", "after", "after", "before"):
    for path in data.rglob("*"):
        if path.is_file():
            with path.open("rb") as f:
                os.fsync(f.fileno())
                os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    cmd = [
        "docker", "run", "--rm", "--network=none", "--cpus=2",
        "--memory=64m", "--memory-swap=64m", "-v", f"{data}:/data",
        "-v", f"{lab}/bin:/probe:ro", "debian:bookworm-slim",
        "sh", "-ec", '"$@"; cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.events',
        "sh", f"/probe/{variant}", "scan", "/data/fixture", "800000",
    ]
    raw, peak, *events = subprocess.check_output(cmd, text=True).splitlines()
    row = json.loads(raw)
    row.update(variant=variant, memory_peak=int(peak),
               binary_sha256=hashlib.sha256((lab / "bin" / variant).read_bytes()).hexdigest(),
               events=dict(item.split() for item in events))
    print(json.dumps(row), flush=True)
    if (row["sha256"] != digest.hexdigest() or row["scanned"] != 800_000
            or any(row["events"][k] != "0" for k in ("oom", "oom_kill"))):
        raise RuntimeError("scan verification or memory failure")
