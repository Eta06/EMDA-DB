"""Compare 1M point reads at 64 MiB. Run in a private Linux workspace."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

IMAGE = "debian@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e"
HERE = Path.cwd()
PROBE = HERE / "economy_index_bench"
N = 1_000_000
# name: (fixture, block KiB, cache MiB)
ARMS = {"A": ("sqlite", None, None), "B": ("plain", None, None),
        "C": ("plain", 4, 8), "D": ("plain", 4, 1)}


def invoke(fixture, phase, *, arm=None, trial=None, block=None, cache=None):
    folder = HERE / "data" / fixture
    kind = {"sqlite": "sqlite", "plain": "economy"}[fixture]
    command = ["docker", "run", "--pull=never", "--rm", "--network=none", "--cpus=2",
               "-v", f"{folder}:/data", "-v", f"{PROBE}:/probe:ro"]
    if phase == "read-base":
        for path in folder.rglob("*"):
            if path.is_file():
                with path.open("rb") as stream:
                    os.fsync(stream.fileno())
                    os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        limit = 64
    else:
        limit = 768
    command += [f"--memory={limit}m", f"--memory-swap={limit}m"]
    if block is not None:
        command += ["-e", f"EMDA_PROBE_CHECKPOINT_BLOCK_BYTES={block * 1024}"]
    if cache is not None:
        command += ["-e", f"EMDA_BENCH_BLOCK_CACHE_BYTES={cache * 1048576}"]
    command += [IMAGE, "sh", "-ec",
                '"$@"; cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.events; '
                'grep "^file " /sys/fs/cgroup/memory.stat', "sh", "/probe", kind, "/data", str(N), phase]
    line, peak, *stats = subprocess.check_output(command, text=True).splitlines()
    counts = {k: int(v) for k, v in (s.split() for s in stats)}
    if counts["oom"] or counts["oom_kill"]:
        raise RuntimeError(counts)
    if phase != "read-base":
        print(line, file=sys.stderr, flush=True)
        return
    row = json.loads(line)
    if (row["engine"] != kind or row["keys"] != N or row["peak_rss_mib"] <= 0
            or [p["verified"] for p in row["passes"]] != [20000, 20000]):
        raise ValueError(row)
    if arm != "A" and any(f"effective_block_bytes={(block or 32) * 1024}" not in p["cache"]
                          for p in row["passes"]):
        raise ValueError("unexpected effective block size")
    row.update(arm=arm, trial=trial, peak_bytes=int(peak), file_after_exit=counts.pop("file"),
               events=counts, sha256=hashlib.sha256(PROBE.read_bytes()).hexdigest())
    print(json.dumps(row, sort_keys=True), flush=True)


if __name__ == "__main__":
    (HERE / "data").mkdir(mode=0o700)
    for fixture in ("sqlite", "plain"):
        (HERE / "data" / fixture).mkdir(mode=0o700)
        invoke(fixture, "prepare")
    for trial, order in enumerate(("ABDC", "BCAD", "CDBA", "DACB")):
        for arm in order:
            fixture, block, cache = ARMS[arm]
            invoke(fixture, "read-base", arm=arm, trial=trial, block=block, cache=cache)
