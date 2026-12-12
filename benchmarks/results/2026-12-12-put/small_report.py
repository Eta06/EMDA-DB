"""Recompute the 64-byte economy follow-up from the archived trial rows."""
import json
from pathlib import Path
from statistics import median

root = Path(__file__).parent
builds = {row["label"]: row["binary"] for row in
          map(json.loads, (root / "raw.jsonl").read_text().splitlines())}
samples = list(map(json.loads, (root / "small.jsonl").read_text().splitlines()))
if len(samples) != 24:
    raise ValueError("expected 12 pairs")
for n, row in enumerate(samples):
    label = ("old", "new", "new", "old")[n % 4]
    if (row["pair"] != n // 2 or row["label"] != label or row["binary"] != builds[label]
            or row["profile"] != "economy" or row["size"] != 64 or row["count"] != 1024
            or not 0 < row["p50_ns"] <= row["p99_ns"] <= row["max_ns"] <= row["wall_ns"]):
        raise ValueError(f"unexpected sample at {n}")
for key in ("wall_ns", "p50_ns", "p99_ns", "max_ns", "driver_cpu_ns"):
    a, b = ([x[key] for x in samples if x["label"] == label] for label in ("old", "new"))
    changes = [100 * (j / i - 1) for i, j in zip(a, b)]
    print(key, median(a), median(b), round(median(changes), 2), sum(x < 0 for x in changes))
