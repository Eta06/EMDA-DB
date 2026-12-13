"""Reject missing, reordered or partial samples before summarizing."""
from collections import defaultdict
import gzip
import json
from pathlib import Path
from statistics import median

from run import KEYS, schedule

cells = defaultdict(list)
commits = defaultdict(list)
with gzip.open(Path(__file__).with_name("runs.jsonl.gz"), "rt") as stream:
    for args, raw in zip(schedule(), stream, strict=True):
        engine, clients, requests, batch = args
        row = json.loads(raw)
        if (row["engine"], row["clients"], row["requests_per_client"],
                row["keys_per_request"]) != args or row["verified_after_reopen"] != KEYS:
            raise ValueError(args)
        if engine == "economy-point":
            syncs, singles = row["group_syncs"], row["single_commits"]
            if not (0 <= singles <= KEYS and 0 < syncs + singles <= KEYS and syncs >= 0):
                raise ValueError(args)
            commits[clients].append(syncs + singles)
        samples = row["samples_ns"]
        if len(samples) != clients or any(len(s) != requests for s in samples):
            raise ValueError(args)
        times = sorted(t for lane in samples for t in lane)
        if times[0] <= 0 or times[-1] > row["wall_ns"]:
            raise ValueError(args)
        cells[clients, batch, engine].append((
            KEYS * 1e9 / row["wall_ns"],
            times[(len(times) - 1) // 2] / 1000,
            times[(99 * len(times) - 1) // 100] / 1000,
            times[-1] / 1e6,
            row["pre_reopen_peak_rss_kib"] / 1024,
            row["reopen_ns"] / 1e6,
        ))

print("| Clients | Keys/commit | Engine | Keys/s | Commit p50 µs | p99 µs | Max ms | Peak MiB | Reopen ms |")
print("|---:|---:|---|---:|---:|---:|---:|---:|---:|")
for (clients, batch, engine), trials in sorted(cells.items()):
    rate, p50, p99, maximum, rss, reopen = map(median, zip(*trials))
    print(f"| {clients} | {batch} | {engine} | {rate:,.0f} | {p50:,.0f} | "
          f"{p99:,.0f} | {maximum:.2f} | {rss:.2f} | {reopen:.2f} |")

print()
print("| Clients | Point commits per trial | Point wins on keys/s | Point wins on p99 |")
print("|---:|---|---:|---:|")
for clients, counts in sorted(commits.items()):
    pairs = list(zip(cells[clients, 1, "economy-point"], cells[clients, 1, "economy"], strict=True))
    rates = sum(a[0] > b[0] for a, b in pairs)
    tails = sum(a[2] < b[2] for a, b in pairs)
    print(f"| {clients} | {', '.join(map(str, counts))} | {rates}/{len(pairs)} | {tails}/{len(pairs)} |")
