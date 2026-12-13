"""Check every scheduled client and report medians plus adjacent wins."""
from collections import defaultdict
import gzip
import json
from pathlib import Path
from statistics import median
from run import schedule
import sys

repeat = sys.argv[1:] == ["--repeat"]

rows = defaultdict(list)
total = 0
with gzip.open(Path(__file__).with_name("repeat.jsonl.gz" if repeat else "runs.jsonl.gz"), "rt") as stream:
    for args, raw in zip(schedule(repeat), stream, strict=True):
        pair, fs, size, n, keys, arm = args
        row = json.loads(raw)
        actual = tuple(row[k] for k in ("pair", "fs", "size", "clients", "verified_after_reopen", "arm"))
        if actual != args or row["engine"] != "economy-point" or row["keys_per_request"] != 1:
            raise ValueError(actual)
        samples = row["samples_ns"]
        if len(samples) != n or any(len(lane) != keys // n for lane in samples):
            raise ValueError(args)
        times = sorted(t for lane in samples for t in lane)
        commits = row["group_syncs"] + row["single_commits"]
        if not 0 < times[0] <= times[-1] <= row["wall_ns"] or not 0 < commits <= keys:
            raise ValueError(args)
        total += keys
        rows[fs, size, n, arm].append((
            keys * 1e9 / row["wall_ns"], times[(99 * keys - 1) // 100] / 1000,
            row["cpu_s"] * 1e6 / keys, row["pre_reopen_peak_rss_kib"], commits,
        ))

print(f"{total:,} insertions verified after reopen. Medians across {10 if repeat else 6} pairs.\n")
print("| FS | Value | Writers | Keys/s | p99 µs | CPU µs/key | Peak KiB | Commits |")
print("|---|---|---:|---|---|---|---|---|")
for fs, size, n, arm in rows:
    if arm != "base":
        continue
    a, b = (rows[fs, size, n, label] for label in ("base", "new"))
    fields = []
    for i, (left, right) in enumerate(zip(zip(*a), zip(*b))):
        first, second = median(left), median(right)
        digits = 2 if i == 2 else 0
        wins = sum(y > x if i == 0 else y < x for x, y in zip(left, right))
        fields.append(f"{first:.{digits}f} → {second:.{digits}f} ({wins})")
    print(f"| {fs} | {size} | {n} | " + " | ".join(fields) + " |")
