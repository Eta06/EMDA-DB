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
    check(len(rows) == (16 if path.parent.name == "control" else 8))
    memory, draws = map(int, path.stem.split("-"))
    check((memory, draws) in ((64, 16), (64, 64), (64, 32), (256, 16)))
    arms = {"A": [], "B": []}
    for i, row in enumerate(rows):
        check(row["binary"] == binary and row["trial"] == i and row["arm"] == "ABBA"[i % 4])
        check(row["engine"] == "economy" and row["keys"] == 1_000_000)
        check(row["limit_mib"] == memory and row["draws"] == draws)
        check(row["before_pages"] and all(v["resident"] == 0 for v in row["before_pages"].values()))
        check(0 < row["peak_bytes"] <= memory * 2**20)
        check(row["events"]["oom"] == row["events"]["oom_kill"] == 0)
        check(len(row["passes"]) == 2)
        for part, label in zip(row["passes"], ("warmup", "continued")):
            check(part["pass"] == label and part["batch"] == 64 and part["verified"] == 12288)
            check(0 < part["p50_us"] <= part["p99_us"] <= part["max_us"] < math.inf)
            check(math.isclose(part["ops_s"], 12288 / part["elapsed_s"]))
            check(part["cpu_ticks"] > 0 and part["read_bytes"] >= 0)
        check(0 < row["open_s"] < math.inf)
        continued = row["passes"][1].copy()
        continued["total_s"] = row["open_s"] + sum(p["elapsed_s"] for p in row["passes"])
        continued["read_mib"] = continued["read_bytes"] / 2**20
        continued.update(continued["memory"])
        check(0 < continued["anonymous_kib"] <= continued["rss_kib"])
        check(0 <= row["file_after_exit"] <= row["peak_bytes"])
        continued["file_mib_after_exit"] = row["file_after_exit"] / 2**20
        continued["peak_mib"] = row["peak_bytes"] / 2**20
        arms[row["arm"]].append(continued)
    print(path)
    for key in ("ops_s", "p50_us", "p99_us", "cpu_ticks", "read_mib", "total_s", "rss_kib",
                "anonymous_kib", "file_mib_after_exit", "peak_mib"):
        a, b = [[r[key] for r in arm] for arm in arms.values()]
        x, y = median(a), median(b)
        change = round(100 * (y / x - 1), 2) if x else "-"
        larger = sum(j > i for i, j in zip(a, b))
        print(key, round(x, 3), round(y, 3), change, "B>A", larger)


if __name__ == "__main__":
    check(re.fullmatch("[a-f0-9]{64}", sys.argv[1]))
    check(len(sys.argv) in (6, 7, 8))
    check({Path(arg).name for arg in sys.argv[2:6]} == {"64-16.jsonl", "64-32.jsonl", "64-64.jsonl", "256-16.jsonl"})
    if len(sys.argv) >= 7:
        check(Path(sys.argv[-1]).parts[-2:] == ("control", "64-64.jsonl"))
    if len(sys.argv) == 8:
        check(Path(sys.argv[6]).parts[-2:] == ("control", "64-32.jsonl"))
    for arg in sys.argv[2:]:
        summarize(Path(arg), sys.argv[1])
