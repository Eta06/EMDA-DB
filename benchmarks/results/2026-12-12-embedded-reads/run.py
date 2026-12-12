"""Run from an empty, private Linux directory next to the benchmark binary."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

IMAGE = "debian@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e"
HERE = Path.cwd()
BINARY = HERE / "economy_index_bench"
N = 1_000_000


def run(folder, kind, limit, cache, phase):
    for file in folder.rglob("*"):
        if file.is_file():
            with file.open("rb") as stream:
                os.fsync(stream.fileno())
                os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    cmd = [
        "docker", "run", "--rm", "--network=none", "--cpus=2",
        "-v", f"{folder}:/data", "-v", f"{BINARY}:/probe:ro",
    ]
    if limit:
        cmd.extend([f"--memory={limit}m", f"--memory-swap={limit}m"])
    if cache is not None:
        cmd.extend(["-e", f"EMDA_BENCH_BLOCK_CACHE_BYTES={cache * 2**20}"])
    cmd.extend([
        IMAGE, "sh", "-ec",
        '"$@"; cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.events; getconf CLK_TCK',
        "sh", "/probe", kind, "/data", str(N), phase,
    ])
    line, peak, *events, hz = subprocess.check_output(cmd, text=True).splitlines()
    counters = dict(item.split() for item in events)
    if any(counters[k] != "0" for k in ("oom_kill", "oom")):
        raise RuntimeError(counters)
    if phase == "prepare":
        print(line, file=sys.stderr)
        return
    row = json.loads(line)
    if row["engine"] != kind or row["keys"] != N or row["peak_rss_mib"] <= 0:
        raise RuntimeError(row)
    if [p["verified"] for p in row["passes"]] != [20_000, 20_000]:
        raise RuntimeError("missing verification")
    row.update(binary_sha256=hashlib.sha256(BINARY.read_bytes()).hexdigest(),
               cgroup_peak_bytes=int(peak), memory_events=counters,
               memory_limit_mib=limit, cache_override_mib=cache, ticks_per_s=int(hz))
    print(json.dumps(row, sort_keys=True), flush=True)


def main():
    data = HERE / "fixtures"
    data.mkdir(mode=0o700)
    for kind in ("store", "economy", "sqlite"):
        (data / kind).mkdir(mode=0o700)
        run(data / kind, kind, None, None, "prepare")
    for limit, order in [
        (256, [("store", None), ("sqlite", None), ("economy", None)]),
        (64, [("economy", None), ("sqlite", None), ("economy", 1), ("economy", 0)]),
    ]:
        for kind, cache in order + order[::-1]:
            run(data / kind, kind, limit, cache, "read-base")


if __name__ == "__main__":
    main()
