"""Summarize phase.py trial medians without pooling requests across files."""
import json
import math
from pathlib import Path
from statistics import median

rows = [json.loads(line) for line in Path(__file__).with_name("phase.jsonl").read_text().splitlines()]
plan = [(n, flag) for n in (110, 220) for flag in (False, True, True, False) * 3]
for row, (size, drain) in zip(rows, plan, strict=True):
    if (row["bytes"] != size or row["drain"] is not drain
            or row["measured"] != 512 or row["warmup"] != 32):
        raise ValueError("unexpected workload")
    for stage in ("append", "range", "xattr", "fsync", "total"):
        pair = row["us"][stage]
        if not (0 <= pair["p50"] <= pair["p99"] and math.isfinite(pair["p99"])):
            raise ValueError(stage)
for size in (110, 220):
    subset = [r for r in rows if r["bytes"] == size]
    print(f"## {size} bytes per append\n")
    print("| Phase (µs) | Default p50 | Range wait p50 | Default p99 | Range wait p99 |")
    print("|---|---:|---:|---:|---:|")
    for stage in ("append", "range", "xattr", "fsync", "total"):
        values = [median(r["us"][stage][q] for r in subset if r["drain"] is flag)
                  for q in ("p50", "p99") for flag in (False, True)]
        print(f"| {stage} | " + " | ".join(f"{v:.2f}" for v in values) + " |")
    if size == 110:
        print()
