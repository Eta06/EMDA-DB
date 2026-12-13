"""Check full coverage and compare each treatment to the same round's control."""
from collections import defaultdict
import gzip
import json
from pathlib import Path
from statistics import median
from run import ARMS, schedule


def load(stream):
    cells = defaultdict(lambda: defaultdict(dict))
    total = 0
    for args, line in zip(schedule(), stream, strict=True):
        r = json.loads(line)
        i, fs, size, n, keys, arm = args
        if tuple(r[k] for k in ("pair", "fs", "size", "clients", "verified_after_reopen", "arm")) != args:
            raise ValueError(args)
        if (r["engine"], r["keys_per_request"], r["requests_per_client"]) != ("economy-point", 1, keys // n):
            raise ValueError(args)
        lanes = r["samples_ns"]
        if len(lanes) != n or any(len(lane) != keys // n for lane in lanes):
            raise ValueError(args)
        times = sorted(t for lane in lanes for t in lane)
        commits = r["group_syncs"] + r["single_commits"]
        if not (0 < times[0] <= times[-1] <= r["wall_ns"] and 0 < commits <= keys):
            raise ValueError(args)
        cell = cells[fs, size, n][i]
        if arm in cell:
            raise ValueError(args)
        cell[arm] = (keys * 1e9 / r["wall_ns"], times[(99 * keys - 1) // 100] / 1000,
                     r["cpu_s"] * 1e6 / keys, r["pre_reopen_peak_rss_kib"], commits)
        total += keys
    return cells, total


def report(cells, total):
    print(f"{total:,} insertions verified after reopen.\n")
    print("| FS | Value | Writers | Arm | Keys/s | p99 µs | CPU µs/key | Peak KiB | Commits | Rate Δ | p99 Δ | p99 wins | Peak Δ | Peak wins |")
    print("|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for (fs, size, n), trials in cells.items():
        for arm in ARMS:
            pairs = [(trial["base"], trial[arm]) for trial in trials.values()]
            rate, tail, cpu, rss, commits = map(median, zip(*(b for _, b in pairs)))
            diffs = [median(100 * (b[j] / a[j] - 1) for a, b in pairs) for j in (0, 1, 3)]
            wins = sum(b[1] < a[1] for a, b in pairs)
            lower = sum(b[3] < a[3] for a, b in pairs)
            comparison = "— | — | — | — | —" if arm == "base" else (
                f"{diffs[0]:+.1f}% | {diffs[1]:+.1f}% | {wins}/{len(pairs)} | {diffs[2]:+.1f}% | {lower}/{len(pairs)}")
            print(f"| {fs} | {size} | {n} | {arm} | {rate:.0f} | {tail:.0f} | {cpu:.2f} | "
                  f"{rss:.0f} | {commits:.1f} | {comparison} |")


if __name__ == "__main__":
    with gzip.open(Path(__file__).with_name("runs.jsonl.gz"), "rt") as stream:
        report(*load(stream))
