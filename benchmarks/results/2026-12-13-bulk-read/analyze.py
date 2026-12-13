"""Validate and summarize paired get_many reports. Run with Python 3.10+."""
import json
import math
import re
import sys
from pathlib import Path
from statistics import median


def check(ok):
    if not ok:
        raise ValueError("incomplete or mismatched report")


def summarize(path, binary):
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    check(len(rows) == 8)
    memory, batch = map(int, path.stem.split("-"))
    check((memory, batch) in ((64, 16), (64, 64), (64, 256), (256, 64)))
    arms = {"A": [], "B": []}
    for i, row in enumerate(rows):
        check(row["binary"] == binary and row["trial"] == i and row["arm"] == "ABBA"[i % 4])
        check(row["engine"] == "economy" and row["keys"] == 1_000_000)
        check(row["limit_mib"] == memory and row["batch"] == batch)
        check(row["before_pages"] and all(v["resident"] == 0 for v in row["before_pages"].values()))
        check(0 < row["peak_bytes"] <= memory * 2**20)
        check(row["events"]["oom"] == row["events"]["oom_kill"] == 0)
        check(len(row["passes"]) == 2)
        for part, label in zip(row["passes"], ("warmup", "continued")):
            check(part["pass"] == label and part["batch"] == batch and part["verified"] == 12288)
            check(0 < part["p50_us"] <= part["p99_us"] <= part["max_us"] < math.inf)
            check(math.isclose(part["ops_s"], 12288 / part["elapsed_s"]))
            check(part["cpu_ticks"] > 0 and part["read_bytes"] >= 0)
        check(0 < row["open_s"] < math.inf)
        continued = row["passes"][1].copy()
        continued["total_s"] = row["open_s"] + sum(p["elapsed_s"] for p in row["passes"])
        continued["read_mib"] = continued["read_bytes"] / 2**20
        arms[row["arm"]].append(continued)
    print(path.name)
    for key in ("ops_s", "p50_us", "p99_us", "cpu_ticks", "read_mib", "total_s"):
        a, b = [[r[key] for r in arm] for arm in arms.values()]
        x, y = median(a), median(b)
        change = round(100 * (y / x - 1), 2) if x else "-"
        larger = sum(j > i for i, j in zip(a, b))
        print(key, round(x, 3), round(y, 3), change, "B>A", larger)


if __name__ == "__main__":
    check(re.fullmatch("[a-f0-9]{64}", sys.argv[1]))
    check(len(sys.argv) == 6 and len({Path(arg).name for arg in sys.argv[2:]}) == 4)
    for arg in sys.argv[2:]:
        summarize(Path(arg), sys.argv[1])
