"""Rebuild the paired comparison from raw per-append samples."""
import gzip
import json
from pathlib import Path
from statistics import median

ARMS = ("control", "reserve", "hint", "both")


def measure(trial, count):
    pairs = trial["samples_ns"]
    if (len(pairs) != count + 32 or trial["warmup"] != 32
            or any(type(t) is not int or t <= 0 for pair in pairs for t in pair)):
        raise ValueError("incomplete timing")
    totals = [a + b for a, b in pairs]
    times = sorted(totals[32:])
    return (median(times), times[(99 * len(times) - 1) // 100], (sum(totals) + trial["setup_ns"]) / len(totals),
            trial["initial_blocks"] * 512, sum(b for a, b in pairs) / sum(totals))


def review(rows, repeat=False):
    arms = ("control", "hint") if repeat else ARMS
    rounds = 6 if repeat else 8
    width = len(arms)
    if len(rows) != 3 * rounds * width:
        raise ValueError(f"expected {3 * rounds * width} trials")
    print("| Bytes | Arm | p50 µs | p99 µs | Mean incl. setup µs | Paired mean change | Wins | Paired p99 change | Initial KiB | fsync share |")
    print("|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for size in (110, 4142, 65582):
        trials = [r for r in rows if r["size"] == size]
        if len(trials) != rounds * width:
            raise ValueError("incomplete size")
        groups = []
        for i in range(rounds):
            block = trials[width*i:width*(i+1)]
            offsets = (0, 1) if repeat else (0, 1, 3, 2)
            if [r["arm"] for r in block] != [arms[(i+j) % width] for j in offsets]:
                raise ValueError("unexpected order")
            groups.append({r["arm"]: measure(r, 1536 if repeat else 512) for r in block})
        for arm in arms:
            mid, tail, mean, space, share = map(median, zip(*(g[arm] for g in groups)))
            changes = [g[arm][2] / g["control"][2] - 1 for g in groups]
            delta = f"{median(changes):+.1%}" if arm != "control" else "—"
            tails = median(g[arm][1] / g["control"][1] - 1 for g in groups)
            wins = f"{sum(x < 0 for x in changes)}/{rounds}" if arm != "control" else "—"
            print(f"| {size} | {arm} | {mid/1000:.0f} | {tail/1000:.0f} | {mean/1000:.0f} | "
                  f"{delta} | {wins} | {tails:+.1%} | {space/1024:,.0f} | {share:.1%} |")


if __name__ == "__main__":
    for name in ("samples", "repeat"):
        print("##", "Two-arm repeat" if name == "repeat" else "Four-arm screen", end="\n\n")
        with gzip.open(Path(__file__).with_name(name + ".jsonl.gz"), "rt") as file:
            review([json.loads(line) for line in file], repeat=name == "repeat")
        if name == "samples":
            print()
