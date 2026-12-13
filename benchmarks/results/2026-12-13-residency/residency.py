"""Linux, private empty directory containing the release example. No global cache flush."""
import ctypes
import hashlib
import json
import mmap
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path.cwd()
PROBE = ROOT / "economy_index_bench"
IMAGE = "debian@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e"
N = 1_000_000
ARMS = {"A": ("economy", 64), "B": ("economy", 97), "C": ("sqlite", 64)}
MINCORE = ctypes.CDLL(None, use_errno=True).mincore
MINCORE.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_ubyte))
MINCORE.restype = ctypes.c_int


def residency(folder):
    # MAP_PRIVATE without touching any mapped file byte. Only report large files.
    result = {}
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.stat().st_size < 1 << 20:
            continue
        if path.stat().st_uid != os.geteuid():
            raise RuntimeError("mincore requires ownership here")
        with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_COPY) as view:
            pages = (len(view) + mmap.PAGESIZE - 1) // mmap.PAGESIZE
            flags = (ctypes.c_ubyte * pages)()
            address = ctypes.addressof(ctypes.c_char.from_buffer(view))
            if MINCORE(address, len(view), flags) != 0:
                raise OSError(ctypes.get_errno(), "mincore")
            result[str(path.relative_to(folder))] = dict(
                pages=pages, resident=sum(b & 1 for b in flags), bytes=len(view))
    return result


def run(kind, limit, phase, *, random_advice=False):
    folder = ROOT / "data" / kind
    command = ["docker", "run", "--pull=never", "--rm", "--network=none", "--cpus=2",
               f"--memory={limit}m", f"--memory-swap={limit}m",
               "-v", f"{folder}:/data", "-v", f"{PROBE}:/probe:ro",
               *(["-e", "PROBE_RANDOM=1"] if random_advice else []),
               IMAGE, "sh", "-ec",
               '"$@"; cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.events; '
               'grep "^file " /sys/fs/cgroup/memory.stat',
               "sh", "/probe", kind, "/data", str(N), phase]
    if phase == "read-stream":
        for path in folder.rglob("*"):
            if path.is_file():
                with path.open("rb") as f:
                    os.fsync(f.fileno())
                    os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        before = residency(folder)
    line, peak, *stats = subprocess.check_output(command, text=True).splitlines()
    counters = {k: int(v) for k, v in (line.split() for line in stats)}
    if counters["oom"] or counters["oom_kill"]:
        raise RuntimeError(counters)
    if phase == "prepare":
        print(line, file=sys.stderr, flush=True)
        return
    after = residency(folder)
    response = json.loads(line)
    if response["engine"] != kind or response["keys"] != N or not after:
        raise ValueError(response)
    if [(p["pass"], p["verified"]) for p in response["passes"]] != [
            ("warmup", 60000), ("continued", 60000)]:
        raise ValueError("incomplete verification")
    response.update(before_pages=before, after_pages=after, page_size=mmap.PAGESIZE,
                    peak_bytes=int(peak), file_after_exit=counters.pop("file"), events=counters,
                    limit_mib=limit)
    return response


if __name__ == "__main__":
    digest = hashlib.sha256(PROBE.read_bytes()).hexdigest()
    if sys.argv[1:] == ["--advice"]:
        for i, arm in enumerate("NRRNNRRNNRRN"):
            row = run("economy", 64, "read-stream", random_advice=arm == "R")
            row.update(trial=i, arm=arm, sha256=digest)
            print(json.dumps(row, sort_keys=True), flush=True)
        sys.exit(0)
    if sys.argv[1:]:
        sys.exit("usage: residency.py [--advice]")
    (ROOT / "data").mkdir(mode=0o700)
    for kind in ("economy", "sqlite"):
        (ROOT / "data" / kind).mkdir(mode=0o700)
        run(kind, 768, "prepare")
    for trial, order in enumerate(("ABC", "BCA", "CAB", "CBA", "ACB", "BAC")):
        for arm in order:
            row = run(*ARMS[arm], "read-stream")
            row.update(trial=trial, arm=arm, sha256=digest)
            print(json.dumps(row, sort_keys=True), flush=True)
