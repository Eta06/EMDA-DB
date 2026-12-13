"""Compare V3 rebuilds at 64 MiB with the prepared checkpoint and test a missing witness."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import pages

ROOT = Path.cwd()
FIXTURE = ROOT / "data/economy/store"
WITNESS = "user.db.commit.v3"
INPUTS = ("records.log", "store.lock", "commit.state")


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            sha.update(chunk)
    return sha.hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def probe(folder, keep):
    original = {name: digest(FIXTURE / name) for name in INPUTS}
    witness = os.getxattr(FIXTURE / "records.log", WITNESS)
    for name in INPUTS:
        path = folder / name
        (shutil.copy2 if keep else shutil.copyfile)(FIXTURE / name, path)
        path.chmod(0o600)
        with path.open("rb") as f:
            os.fsync(f.fileno())
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    require((WITNESS in os.listxattr(folder / "records.log")) == keep, "fixture witness")
    before = pages.residency(folder)
    require(before and not any(v["resident"] for v in before.values()), "warm log")
    started = time.monotonic()
    proc = subprocess.run([
        "docker", "run", "--rm", "--pull=never", "--network=none", "--cpus=2", "--memory=64m",
        "--memory-swap=64m", "-v", f"{folder}:/lab/projects/points/data",
        "-v", f"{ROOT / 'B'}:/server:ro", pages.IMAGE, "sh", "-c",
        '/server rebuild-economy-data /lab/projects/points/data; code=$?; '
        'cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.events; exit "$code"'
    ], text=True, capture_output=True, timeout=180)
    elapsed = time.monotonic() - started
    peak, *lines = proc.stdout.splitlines()
    events = {k: int(v) for k, v in (line.split() for line in lines)}
    require(events["oom"] == events["oom_kill"] == 0 and 0 < int(peak) <= 64 << 20, "memory")
    require(original == {name: digest(folder / name) for name in INPUTS}, "inputs changed")
    names = set(INPUTS)
    if keep:
        require(proc.returncode == 0, proc.stderr)
        require(os.getxattr(folder / "records.log", WITNESS) == witness, "changed V3 witness")
        for name in ("checkpoint.selection", "base.emda-cp"):
            require(digest(folder / name) == digest(ROOT / "rebuilt" / name), "rebuild mismatch")
            names.add(name)
    else:
        require(proc.returncode == 1 and "missing or invalid metadata commit witness" in proc.stderr,
                "missing witness not refused as expected")
        require(WITNESS not in os.listxattr(folder / "records.log"), "unexpected witness")
    require({p.name for p in folder.iterdir()} == names, "unexpected files")
    return dict(with_witness=keep, elapsed_s=elapsed, events=events, peak_bytes=int(peak),
                exit_code=proc.returncode, files={name: digest(folder / name) for name in sorted(names)})


if __name__ == "__main__":
    os.umask(0o077)
    results = []
    for keep in (False, True, True, True):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            results.append(probe(Path(folder), keep))
    print(json.dumps(dict(binary=digest(ROOT / "B"), trials=results), indent=2))
