"""Paired economy_index_bench trials on the same pristine fixture (Unix)."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import statistics
import subprocess
import sys
import time

ORDER = ("base", "candidate", "candidate", "base")
# Run with a fresh user scope so peak and OOM counts belong to this trial.
# No interpreter other than the waiting bash shell remains in the scope.
SCOPE = r"""
set -eu
cg=/sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)
"$@"
printf 'scope %s %s %s\n' "$(<"$cg/memory.max")" "$(<"$cg/memory.swap.max")" "$(<"$cg/memory.peak")"
while read -r name value; do
    case "$name" in oom|oom_kill|oom_group_kill) echo "event $name $value";; esac
done <"$cg/memory.events"
"""


def evict_fixture(fixture):
    # Only advise away clean pages of these two benchmark files, never global caches.
    files = [fixture / "store" / "records.log", fixture / "managed.checkpoint"]
    for path in files:
        with path.open("rb") as f:
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    resident = subprocess.check_output(
        ["fincore", "--noheadings", "--bytes", "--output", "RES", *files], text=True
    )
    if [int(x) for x in resident.split()] != [0, 0]:
        raise ValueError(f"could not start with both files evicted: {resident!r}")


def invoke(cmd, **env):
    # Whole subprocess including open, working set setup and output. The
    # GET-only measurements come from the Rust code inside this interval.
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.monotonic()
    text = subprocess.check_output(cmd, env={**os.environ, **env}, text=True)
    elapsed = time.monotonic() - start
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = after.ru_utime - before.ru_utime + after.ru_stime - before.ru_stime
    return text, dict(process_cpu_ms=round(1000 * cpu, 3), process_wall_ms=round(1000 * elapsed, 3))


def run(args, binary, capacity):
    env = dict(EMDA_BENCH_BLOCK_CACHE_BYTES=str(capacity), EMDA_PROBE_CHECKPOINT_BLOCK_BYTES="32768")
    cmd = [binary, "economy", args.fixture.resolve(), str(args.keys), "cache-read"]
    if args.cold_64m:
        evict_fixture(args.fixture)
        cmd = ["systemd-run", "--user", "--scope", "--quiet", "-p", "MemoryMax=64M",
               "-p", "MemorySwapMax=0", "--", "bash", "-c", SCOPE, "run", *cmd]
    text, data = invoke(cmd, **env)
    lines = text.splitlines()
    if args.cold_64m:
        _, maximum, swap, peak = lines[3].split()
        events = {key: int(value) for _, key, value in (line.split() for line in lines[4:])}
        if (int(maximum), int(swap)) != (64 << 20, 0) or int(peak) <= 0:
            raise ValueError(lines[3:])
        if events != {"oom": 0, "oom_kill": 0, "oom_group_kill": 0}:
            raise ValueError(events)
        data.update(memory_max=int(maximum), swap_max=int(swap), peak_bytes=int(peak),
                    events=events, resident_before=[0, 0])
        lines = lines[:3]
    rows = [json.loads(s) for s in lines]
    if [r["phase"] for r in rows] != ["warmup", "wide", "hot"]:
        raise ValueError(rows)
    for row in rows:
        expected = dict(reads=20000, keys=args.keys, limit_bytes=capacity,
                        active_keys=64 if row["phase"] == "hot" else args.keys)
        if not expected.items() <= row.items() or not (
            0 <= row["cache_bytes"] <= capacity and row["hits"] >= 0 and row["misses"] >= 0
            and row["hits"] + row["misses"] == (20000 if capacity else 0)
            and row["reads_s"] > 0 and 0 <= row["p50_us"] <= row["p99_us"]
        ):
            raise ValueError(row)
    return dict(**data, rows=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--cycles", default=4, type=int)
    parser.add_argument("--limits", nargs="+", default=[8388608, 0, 33554432], type=int)
    parser.add_argument("--keys", type=int, default=500000)
    parser.add_argument("--cold-64m", action="store_true",
                        help="Linux cgroup v2 only, evict the test log and checkpoint before each process")
    args = parser.parse_args()
    if args.cycles < 1 or args.keys < 64 or min(args.limits) < 0:
        parser.error("expected positive cycles, >=64 keys and nonnegative cache limits")
    bins = {name: getattr(args, name).resolve(strict=True) for name in set(ORDER)}
    hashes = {arm: hashlib.sha256(b.read_bytes()).hexdigest() for arm, b in bins.items()}
    for capacity in args.limits:
        rates, reference = {}, {}
        for trial, arm in enumerate(ORDER * args.cycles):
            result = run(args, bins[arm], capacity)
            for row in result["rows"]:
                phase = row["phase"]
                counts = {k: v for k, v in row.items() if k not in ("reads_s", "p50_us", "p99_us")}
                if counts != reference.setdefault(phase, counts):
                    raise ValueError((counts, reference[phase]))
                rates.setdefault((arm, phase), []).append(row["reads_s"])
            print(json.dumps(dict(trial=trial, build=arm, binary_sha256=hashes[arm],
                                  capacity=capacity, **result), separators=(",", ":")), flush=True)
        for phase in ("wide", "hot"):
            a, b = [statistics.median(rates[arm, phase]) for arm in ("base", "candidate")]
            print(f"{capacity} {phase} {a:.0f} -> {b:.0f} {100 * (b / a - 1):+.2f}%", file=sys.stderr)


if __name__ == "__main__":
    main()
