"""Check trial coverage and print medians and adjacent-pair win counts."""
import json
import statistics
import sys
from itertools import product

cases = {"_".join(fields) for fields in product(
    ("prefix", "counter", "scatter", "shared", "short", "skew"), ("true", "false"), ("snapshot", "transaction")
)}
with open(sys.argv[1]) as f:
    trials = [json.loads(line) for line in f]
arm = sys.argv[2] if len(sys.argv) > 2 else "kv17"
if arm != "kv17":
    raise ValueError("unknown candidate")
if [t["arm"] for t in trials] != ["base2", arm, arm, "base2"] * 4:
    raise ValueError("incomplete or misordered trials")
for t in trials:
    if set(t["times"]) != cases or any(type(v) is not int or v <= 0 for v in t["times"].values()):
        raise ValueError("missing or invalid measurement")
for case in sorted(cases):
    x, y = [[r["times"][case] / 262144 for r in trials if r["arm"] == name]
            for name in ("base2", arm)]
    m, n = map(statistics.median, (x, y))
    wins = sum(i > j for i, j in zip(x, y))
    print(f"{case:<27} {m:6.1f} {n:6.1f} {100 * (n / m - 1):+6.2f}% {wins}/8")
