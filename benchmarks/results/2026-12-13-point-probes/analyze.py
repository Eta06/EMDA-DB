"""Summarize independent process samples, paired by ABBA cycle."""
import json
import sys
from pathlib import Path
from statistics import median

if sys.argv[1:] not in ([], ["--forced"]):
    raise SystemExit("usage: analyze.py [--forced]")
forced = bool(sys.argv[1:])
arm_b = "inline" if forced else "new"
source = Path(__file__).with_name("paired2.jsonl" if forced else "paired.jsonl")
data = [json.loads(line) for line in source.read_text().splitlines()]
if [r["arm"] for r in data] != ["base", arm_b, arm_b, "base"] * 4:
    raise ValueError("incomplete comparison")


def summary(name, values):
    a, b = [[v for v, r in zip(values, data) if r["arm"] == arm] for arm in ("base", arm_b)]
    if len(a) != 8 or len(b) != 8 or min(a + b) <= 0:
        raise ValueError(name)
    cycles = [round(100 * (median(b[i:i+2]) / median(a[i:i+2]) - 1), 2)
              for i in range(0, 8, 2)]
    print(name, round(median(a), 3), round(median(b), 3),
          round(100 * (median(b) / median(a) - 1), 2), cycles)


for kind in ("true_snapshot", "true_transaction", "false_snapshot", "false_transaction"):
    summary(kind + " ns/read", [r["sessions_ns"][kind] / 262144 for r in data])

for limit in ("8388608", "0"):
    for i, phase in enumerate(("warmup", "wide", "hot")):
        rows = [r["caches"][limit][i] for r in data]
        if any(r["phase"] != phase or r["reads"] != 20000 or r["keys"] != 500000
               or r["limit_bytes"] != int(limit) for r in rows):
            raise ValueError(phase)
        for field in ("hits", "misses", "active_keys", "cache_bytes"):
            if len({r[field] for r in rows}) != 1:
                raise ValueError(field)
        for metric in ("reads_s", "p99_us"):
            summary(f"{limit} {phase} {metric}", [r[metric] for r in rows])
