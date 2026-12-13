"""Validate the burst matrix and print paired totals."""
from collections import defaultdict
import json
import math
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent


def check(condition, label):
    if not condition:
        raise ValueError(label)


def analyze(path):
    pairs = defaultdict(list)
    expected = "736fdca165cdcc9ca37fe34a22a6f383ae3e1c63a8af79206e137936e33745ff"
    arms = [(50, 30), (250, 30), (250, 4), (50, 4)]
    order = [(cap, wait, width) for cap in (16, 6) for wait, width in arms + arms[::-1]]
    data = [json.loads(line) for line in path.read_text().splitlines()]
    check(len(data) == len(order), "trial count")
    for row, arm in zip(data, order):
        gate = row["admission"]
        check((row["cap"], gate["wait_ms"], row["width"]) == arm, "arm order")
        check(row["binary"] == expected and row["writers"] == 30, "server and writer count")
        for key in ("wave_ms", "reclaim_ms"):
            check(len(row[key]) == 8 and all(math.isfinite(t) and t > 0 for t in row[key]), key)
        refusals = [row["project_busy"], gate["sql_storage_busy"]]
        for queue in ("statement", "transaction"):
            check(gate[queue]["deadline"] == 0, "timeout")
            refusals.extend([gate[queue]["full"], gate[queue]["expired"]])
        ok, busy = row["applied"]["count"], row["busy"]["count"]
        check(all(type(c) is int and c >= 0 for c in refusals + [ok, busy]), "counts")
        check(sum(refusals) == busy and ok + busy == row["verified_per_phase"] == 240, "totals")
        pairs[arm].append(row)
    for arm, rows in pairs.items():
        waves = [t for r in rows for t in r["wave_ms"]]
        print(*arm, sum(r["applied"]["count"] for r in rows),
              sum(r["project_busy"] for r in rows),
              *(sum(r["admission"]["statement"][k] for r in rows) for k in ("full", "expired")),
              round(median(waves), 2), max(waves))


if __name__ == "__main__":
    analyze(HERE / "mac.jsonl")
