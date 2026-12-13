"""Mixed read/write measurements in a new, disposable Linux lab."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pages


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare():
    (pages.ROOT / "data/economy").mkdir(mode=0o700, parents=True)
    pages.PROBE = pages.ROOT / "prepare"
    for phase in ("prepare", "reclaim"):
        pages.run("economy", 768, phase)


def trial(folder, binary, batch, arm, limit):
    shutil.copytree(pages.ROOT / "data/economy", folder)
    for path in folder.rglob("*"):
        if path.is_file():
            with path.open("rb") as f:
                os.fsync(f.fileno())
                os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    before = pages.residency(folder)
    if not before or any(v["resident"] for v in before.values()):
        raise ValueError(before)
    flags = ["-e", "HOLD=1"] if arm == "A" else []
    cmd = [
        "docker", "run", "--pull=never", "--rm", "--network=none", "--cpus=2",
        f"--memory={limit}m", f"--memory-swap={limit}m",
        "-v", f"{folder}:/data", "-v", f"{binary}:/probe:ro",
        "-e", f"BATCH={batch}", *flags, pages.IMAGE, "sh", "-ec",
        '/probe economy /data 1000000 mixed; cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.events',
    ]
    line, peak, *events = subprocess.check_output(cmd, text=True).splitlines()
    report = json.loads(line)
    report.update(arm=arm, limit=limit, peak_bytes=int(peak), before=before,
                  events={key: int(n) for key, n in (event.split() for event in events)})
    if report["held"] != (arm == "A") or report["batch"] != batch:
        raise ValueError("wrong probe mode")
    if report["events"]["oom"] or report["events"]["oom_kill"]:
        raise ValueError("OOM")
    return report


def run():
    binary = pages.ROOT / "mixed"
    sha = digest(binary)
    for batch, limit in [(64, 64), (256, 64), (64, 256)]:
        for i, arm in enumerate("ABBA" * 2):
            with tempfile.TemporaryDirectory(dir=pages.ROOT) as temp:
                row = trial(Path(temp) / "copy", binary, batch, arm, limit)
                row.update(trial=i, binary=sha)
                print(json.dumps(row, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--prepare"]:
        prepare()
    elif not sys.argv[1:]:
        run()
    else:
        sys.exit("usage: run.py [--prepare]")
