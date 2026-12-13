"""Verify the full 16-process schedule and summarize process medians in µs."""
from collections import defaultdict
import json
import math
from pathlib import Path
from statistics import median
import sys

report = json.loads(Path(sys.argv[1]).read_text())
hashes = report["sha256"]
if hashes["baseline"] == hashes["candidate"] or hashes["candidate"] != hashes["worker"]:
    raise ValueError("need distinct servers with the candidate worker")
data = defaultdict(list)
rows = iter(report["trials"])
fields = ("mean_ns", "p50_ns", "p99_ns", "ingress_cpu_ns", "worker_cpu_ns")
for i, arm in enumerate("abbabaabbaababba"):
    for profile in ("ordinary", "economy")[::1 if i % 2 == 0 else -1]:
        for cell in ("control", "filtered", "long", "denied"):
            row = next(rows)
            expected = 0 if arm == "b" and cell == "denied" else 200
            if (row["trial"], row["arm"], row["profile"], row["cell"],
                row["calls"], row["connections"]) != (i, arm, profile, cell, 200, expected):
                raise ValueError(row)
            if not 0 < row["p50_ns"] <= row["p99_ns"] or row["mean_ns"] <= 0:
                raise ValueError(row)
            for key in fields:
                n = row[key]
                if not math.isfinite(n) or n < 0:
                    raise ValueError(row)
                data[profile, cell, key, arm].append(n / 1000)
if next(rows, None) is not None:
    raise ValueError("unexpected extra trial")

print("Profile, cell, µs", *(key.removesuffix("_ns") for key in fields))
for profile in ("ordinary", "economy"):
    for cell in ("control", "filtered", "long", "denied"):
        print(profile, cell, end=" ")
        for key in fields:
            a, b = (data[profile, cell, key, arm] for arm in "ab")
            wins = sum(y < x for x, y in zip(a, b))
            print(f"{median(a):.1f}→{median(b):.1f}({wins}/8)", end=" ")
        print()
