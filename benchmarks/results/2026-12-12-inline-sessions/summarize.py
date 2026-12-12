"""Report median times and paired changes for a completed run."""

import csv
import statistics
import sys

times = {}
with open(sys.argv[1], newline="") as source:
    for row in csv.DictReader(source):
        key = (row["inline"], row["session"], int(row["pair"]), row["revision"])
        assert key not in times and int(row["reads"]) == 262144
        times[key] = int(row["elapsed_ns"]) / int(row["reads"])
assert len(times) == 48
for inline in ("true", "false"):
    for session in ("snapshot", "transaction"):
        baseline, candidate = [
            [times[inline, session, i, rev] for i in range(1, 7)]
            for rev in ("v0.8.0", "9905718f")
        ]
        changes = [100 * (b / a - 1) for a, b in zip(baseline, candidate)]
        print(inline, session, "ns/read", round(statistics.median(baseline), 1),
              round(statistics.median(candidate), 1),
              "paired change %", round(statistics.median(changes), 2),
              "individual %", [round(c, 2) for c in changes])
