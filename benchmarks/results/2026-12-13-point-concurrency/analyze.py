"""Compare the original guard (A) and the shorter guard (B)."""
import json
import math
import re
from pathlib import Path
from statistics import median


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check(rows, linux):
    require(len(rows) == 12, "expected three ABBA cycles")
    hashes = set()
    for i, row in enumerate(rows):
        arm = "ABBA"[i % 4]
        require(row["trial"] == i and row["arm"] == arm, "trial order")
        digest = row["binary" if linux else "sha"]
        require(re.fullmatch("[0-9a-f]{64}", digest), "binary digest")
        hashes.add((arm, digest))
        if linux:
            require(row["held"] is (arm == "A"), "lock policy")
            require(row["before"] and all(v["resident"] == 0 for v in row["before"].values()),
                    "resident fixture")
            require(row["events"]["oom"] == row["events"]["oom_kill"] == 0
                    and 0 < row["peak_bytes"] <= row["limit"] * 2**20, "memory")
            require(row["puts"] == 800 and row["gets"] == 16000, "Linux counts")
        else:
            require(row["mixed"]["puts"] == 400 and row["mixed"]["gets"] == 160000, "Mac counts")
            require([c["phase"] for c in row["cache"]] == ["warmup", "wide", "hot"], "phases")
            for c, control in zip(row["cache"], rows[0]["cache"]):
                require(c["reads"] == 20000 and c["hits"] == control["hits"]
                        and c["misses"] == control["misses"], "cache workload")
    require(len(hashes) == 2 and len({digest for _, digest in hashes}) == (1 if linux else 2),
            "changed binary")


def compare(rows, name, get):
    a, b = ([get(r) for r in rows if r["arm"] == arm] for arm in "AB")
    require(all(0 < x < math.inf for x in a + b), "metric")
    print(name, round(median(a), 5), round(median(b), 5),
          round((median(b) / median(a) - 1) * 100, 2), sum(y < x for x, y in zip(a, b)))


def summarize(rows, linux):
    check(rows, linux)
    for key in ["elapsed", "put_p50", "put_p99", "get_p50", "get_p99"]:
        compare(rows, key, lambda r: (r if linux else r["mixed"])[key])
    if not linux:
        for j in [1, 2]:
            for key in ["reads_s", "p99_us"]:
                compare(rows, rows[0]["cache"][j]["phase"] + " " + key,
                        lambda r: r["cache"][j][key])


if __name__ == "__main__":
    print("metric A B change_percent pairs_B_lower")
    print("Mac")
    summarize([json.loads(line) for line in Path("report.jsonl").read_text().splitlines()], False)
    data = [json.loads(line) for line in Path("linux.jsonl").read_text().splitlines()]
    require(len(data) == 24 and len({r["binary"] for r in data}) == 1, "Linux series")
    for limit in (64, 256):
        print("Linux MiB", limit)
        summarize([r for r in data if r["limit"] == limit], True)
