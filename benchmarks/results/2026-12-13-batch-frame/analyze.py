"""Validate the order and show medians across the eight processes per arm."""
from collections import defaultdict
from pathlib import Path
from statistics import median
import sys

rows = iter(Path(sys.argv[1]).read_text().splitlines())
results = defaultdict(list)
for trial, arm in enumerate("abbabaabbaababba"):
    for profile in ("ordinary", "economy"):
        for shape in [(64, 1, 2000), (64, 64, 1000), (1984, 64, 400), (32512, 4, 400)]:
            row = next(rows).split()
            if row[:3] != [str(trial), profile, arm] or tuple(map(int, row[3:6])) != shape:
                raise ValueError(row)
            mean, p50, p99 = map(int, row[6:])
            if not (mean > 0 and 0 < p50 <= p99):
                raise ValueError(row)
            results[profile, shape, arm].append((mean, p50, p99))
if next(rows, None) is not None:
    raise ValueError("extra rows")
for profile, shape, arm in results:
    if arm == "a":
        old, new = (list(map(median, zip(*results[profile, shape, a]))) for a in "ab")
        print(profile, shape, old, new, round(100 * (new[0] / old[0] - 1), 1))
