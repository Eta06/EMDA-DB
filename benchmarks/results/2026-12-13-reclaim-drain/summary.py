"""Validate paired samples and show per-process medians plus pooled tails."""
import json
import math
from pathlib import Path
import re
from statistics import median

def require(valid, message):
    if not valid:
        raise ValueError(message)

def summarize(path):
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    schedule = [(a, n) for a in "ABBABAAB" for n in (4, 0)]
    require([(r["arm"], r["lanes"]) for r in rows] == schedule, "trial schedule")
    hashes = {}
    print(path.name)
    for row in rows:
        arm = row["arm"]
        digest = row["binary"]
        require(re.fullmatch("[0-9a-f]{64}", digest) and
                hashes.setdefault(arm, digest) == digest, "binary changed")
        times = row["ms"]
        require(len(times) == 32 and all(type(t) is float and math.isfinite(t)
                and t > 0 for t in times) and row["median_ms"] == median(times), "timings")
        require(len(row["writes"]) == row["lanes"] and
                all(type(n) is int and 0 < n <= 8000 for n in row["writes"]), "writers")
    require(hashes["A"] != hashes["B"], "expected distinct builds")
    for lanes in (4, 0):
        for arm in ("A", "B"):
            subset = [r for r in rows if (r["arm"], r["lanes"]) == (arm, lanes)]
            times = sorted(t for r in subset for t in r["ms"])
            medians = [r["median_ms"] for r in subset]
            print(arm, lanes, "trial medians", [round(t, 3) for t in medians],
                  "median", round(median(medians), 3),
                  "pooled p95", round(times[math.ceil(len(times)*.95)-1], 3),
                  "writes", sum(sum(r["writes"]) for r in subset))

if __name__ == "__main__":
    for filename in ("mac.jsonl", "linux.jsonl"):
        summarize(Path(__file__).with_name(filename))
