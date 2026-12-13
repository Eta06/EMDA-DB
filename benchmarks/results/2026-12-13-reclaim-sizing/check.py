"""Check every scan against the original fixture and report timing in ms."""
from pathlib import Path
import re
from statistics import median

digest = "a54d5b5322ff1162b52298fe34dcf986d65aab4b9b369f8417eaa147ed4aa7d3"
lines = Path(__file__).with_name("paired.txt").read_text().splitlines()
measurements = {"A": [], "B": []}
if len(lines) != 32:
    raise ValueError("expected eight runs")
for i, arm in enumerate("ABBABAAB"):
    label, events, reclaim, scan = lines[4*i:4*i+4]
    if (label != arm or "old_bytes=49750311 new_bytes=49750311 live_keys=250000 " not in reclaim
            or f"scanned=250000 sha256={digest} " not in scan):
        raise ValueError(f"invalid run {i}")
    match = re.match(r"reclaim_us=(\d+) events=\[\(Folded, (\d+)\), \(MarkerBegun, (\d+)\)", events)
    if not match:
        raise ValueError("invalid event series")
    total, start, end = map(int, match.groups())
    if not 0 < start < end < total:
        raise ValueError("event order")
    measurements[arm].append((total, end - start))
for arm, samples in measurements.items():
    print(arm, "median total and Folded to MarkerBegun (ms)",
          *(median(series)/1000 for series in zip(*samples)))
