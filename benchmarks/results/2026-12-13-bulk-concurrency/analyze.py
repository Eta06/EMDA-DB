"""Validate all 24 mixed trials before comparing medians of per-process results."""
import gzip
import json
import math
import re
import sys
from statistics import median


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def check(row, digest, trial, batch, limit):
    arm = "ABBA"[trial % 4]
    require(row["binary"] == digest and row["arm"] == arm and row["trial"] == trial,
            "unexpected executable or trial order")
    require(row["held"] is (arm == "A") and row["batch"] == batch and row["limit"] == limit,
            "unexpected lock policy or workload")
    require(row["before"] and all(v["resident"] == 0 for v in row["before"].values()),
            "fixture had resident pages before launch")
    require(row["events"]["oom"] == row["events"]["oom_kill"] == 0 and
            0 < row["peak_bytes"] <= limit * 2**20, "memory check failed")
    rounds = 16384 // batch
    require(row["rounds"] == rounds == row["reopened_put"] and
            row["verified_bulk"] == 16384 and row["verified_get"] == 8 * rounds,
            "result count mismatch")
    stats = {}
    for lane, count in (("get", 8 * rounds), ("bulk", rounds), ("put", rounds)):
        times = sorted(row[lane + "_ns"])
        require(len(times) == count and all(type(t) is int and t > 0 for t in times),
                "invalid latency samples")
        for p in (50, 99, 100):
            stats[f"{lane}_p{p}_us"] = times[math.ceil(count * p / 100) - 1] / 1000
    for k in ("elapsed_s", "open_s", "cpu_ticks", "peak_rss_mib"):
        require(0 < row[k] < math.inf, k)
        stats[k] = row[k]
    stats["total_s"] = row["elapsed_s"] + row["open_s"]
    stats["read_mib"] = row["read_bytes"] / 2**20
    return stats


def analyze(path, digest):
    require(re.fullmatch("[0-9a-f]{64}", digest), "binary hash required")
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt") as source:
        rows = [json.loads(line) for line in source]
    require(len(rows) == 24, "missing or extra trials")
    for index, (batch, limit) in enumerate(((64, 64), (256, 64), (64, 256))):
        series = [check(row, digest, i, batch, limit)
                  for i, row in enumerate(rows[index * 8:index * 8 + 8])]
        print(f"batch={batch} limit={limit} MiB")
        for k in series[0]:
            a, b = [[series[i][k] for i in arm] for arm in ((0, 3, 4, 7), (1, 2, 5, 6))]
            x, y = median(a), median(b)
            change = f"{100 * (y / x - 1):+.2f}%" if x else "-"
            print(k, round(x, 3), round(y, 3), change, "lower", sum(r < l for l, r in zip(a, b)))


if __name__ == "__main__":
    analyze(*sys.argv[1:])
