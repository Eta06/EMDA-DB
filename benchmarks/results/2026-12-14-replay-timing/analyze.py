"""Linux only for capture. Offline analysis needs Python 3.10+."""
from bisect import bisect_right
from collections import Counter
import gzip
import json
from pathlib import Path

from bounds import upper_bounds


def require(ok):
    if not ok:
        raise ValueError("inconsistent trace")


def analyze(row):
    samples, starts, wall = row["commit_ns"], row["starts"], row["wall_ns"]
    require(len(samples) == len(starts) == row["requests"] == 3200)
    require(row["killed"] == -9 and row["verified"] == 256 and row["first_read_ns"] > 0)
    require(row["cache"][2] == row["cgroup"]["oom"] == row["cgroup"]["oom_kill"] == 0)
    require(row["tail"] + row["merged_end"] == 58 + 3200 * 66042)
    require(row["profile"] == "economy" and row["bytes_per_value"] == 4096 and row["width"] == 16)
    steps = [line.split(" outcome=")[1] for line in row["event"]]
    require(steps[-1] == "Ok(Merged { inputs: 3, entries: 257 })")
    require(steps[:-1] == (["Ok(ReplayPublished)"] * 3 if row["arm"] == "C" else []))
    lane_times = [samples[i:i+800] for i in range(0, 3200, 800)]
    bounds = upper_bounds(lane_times, wall)
    ordered = sorted(starts)
    for i, (start, ns, bound) in enumerate(zip(starts, samples, bounds, strict=True)):
        require(0 <= start < start + ns <= wall)
        if i % 800:
            require(starts[i-1] + samples[i-1] <= start)
        require(bisect_right(ordered, start + ns) <= bound)
    offset, prior = -1, 0
    phases = ("rollover", "append", "sync", "publish")
    intervals = []
    rolls = []
    for position, gate, append, sync, durable, end, rolled in row["spans"]:
        require(offset < position < row["merged_end"] + row["tail"])
        require((position - 58) % 66042 == 0 and rolled in ("true", "false"))
        require(prior <= gate <= append <= sync <= durable <= end <= wall)
        require(end - gate >= 5_000_000)
        if rolled == "true":
            rolls.append((position - 58) // 66042)
        times = [gate, append, sync, durable, end]
        for name, left, right in zip(phases, times[:-1], times[1:], strict=True):
            if name == "rollover" and rolled == "false":
                name = "prepare"
            intervals.append((name, left, right))
        prior, offset = end, position
    require(rolls == ([1016, 2032, 3048] if row["arm"] == "A" else []))
    for start, ns in zip(starts, samples, strict=True):
        if ns <= 50_000_000:
            continue
        covered = Counter()
        for name, left, right in intervals:
            covered[name] += max(0, min(start + ns, right) - max(start, left))
        require(sum(covered.values()) <= ns)
        label = next((k for k, v in covered.items() if 2*v > ns), "other")
        yield label, ns, row["pair"], dict(covered)


def main():
    with gzip.open(Path(__file__).with_name("timing.jsonl.gz"), "rt") as f:
        header = json.loads(next(f))
        rows = list(map(json.loads, f))
    require(header["server"] == "0f00c6ea5e6894cadb9c01c0cc42b12ab05fc300bff5359cd681ef9a23bd54b4")
    require(header["cpus"] == [2, 3])
    require([(r["pair"],r["arm"]) for r in rows] == [
        (i, a) for i, order in enumerate(["AC", "CA", "CA", "AC"] * 2) for a in order])
    print(header)
    for arm in "AC":
        group = [r for r in rows if r["arm"] == arm]
        slow = [s for row in group for s in analyze(row)]
        print(arm, "slow", len(slow), Counter(s[0] for s in slow))
        nested = [sum(a < b and b+e < a+d for b,e in zip(r["starts"], r["commit_ns"]))
                  for r in group for a,d in zip(r["starts"], r["commit_ns"]) if d > 50_000_000]
        print("completed calls strictly inside each slow request", Counter(nested))
        print("worst", max(slow, key=lambda x: x[1], default=None))
        print("max sync ms in traced spans", max(t[4]-t[3] for r in group for t in r["spans"]) / 1e6)
        print("worst call ms", max(max(r["commit_ns"]) for r in group)/1e6)


if __name__ == "__main__":
    main()
