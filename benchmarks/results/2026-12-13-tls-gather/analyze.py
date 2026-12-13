"""Validate the paired pilot runs and print per-arm medians."""
import json
from pathlib import Path
from statistics import median

BINARY = "40aeba36a389e9d87a692a2e67854ea3b9395cbd600ad41091832afde91ab882"
RUNS = [
    ("smoke", [4], 512, 1),
    ("sustained", [4, 1], 2048, 1),
    ("sporadic", [4], 2048, 1),
    ("deletes", [4], 2048, 1),
    ("repeat", [4], 4096, 2),
    ("repeat-deletes", [4], 4096, 2),
]


def check(row, ops, name):
    n = row["clients"]
    deleted = n * ((ops // n) // 5) if name.endswith("deletes") else 0
    g = row["stats"]["GATHER_STATS"]
    if (row["ops"] != ops or row["verified"] != ops - deleted
            or g["records"] != ops or g["profile"] != row["profile"]
            or g["enabled"] != bool(row["arm"]) or (n == 1 and g["waits"])
            or row["think_us"] != (1000 if name == "sporadic" else 0)
            or not 0 < row["syncs"] <= ops
            or not 0 < row["p50_us"] <= row["p95_us"] <= row["p99_us"] <= row["max_us"]):
        raise ValueError(f"{name}: inconsistent verification, counters or workload")


def report(name, rows):
    print(name, rows[0]["profile"], rows[0]["clients"], end=" ")
    for key in ["ops_per_sec", "syncs", "p50_us", "p99_us"]:
        a, b = (median(r[key] for r in rows if r["arm"] == arm) for arm in (0, 1))
        print(f"{key} {a:.1f}->{b:.1f} ({100*(b/a-1):+.1f}%)", end=" ")
    print()


def main():
    digests = set()
    writes = verified = 0
    for name, clients, ops, cycles in RUNS:
        rows = [json.loads(line) for line in Path(name + ".jsonl").read_text().splitlines()]
        arms = [0, 1, 1, 0] * cycles
        expected = [(p, n, a) for p in ("economy", "ordinary") for n in clients for a in arms]
        if [(r["profile"], r["clients"], r["arm"]) for r in rows] != expected:
            raise ValueError(f"{name}: unexpected trial order or missing trial")
        for row in rows:
            check(row, ops, name)
            digests.add(row["binary"])
            writes += ops
            verified += row["verified"]
        for i in range(0, len(rows), len(arms)):
            report(name, rows[i:i + len(arms)])
    if len(digests) != 1:
        raise ValueError("binary changed")
    digest = digests.pop()
    print("binary", digest, "original" if digest == BINARY else "rebuild")
    print("writes", writes, "final key checks", verified)


if __name__ == "__main__":
    main()
