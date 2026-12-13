"""Check build identity and trial order before comparing paired observations."""
import json
from pathlib import Path
from statistics import median

ORDER = ["base", "new", "new", "base"] * 12


def read(file, order):
    rows = [json.loads(line) for line in Path(file).read_text().splitlines()]
    if [r["arm"] for r in rows] != order:
        raise ValueError("incomplete series")
    hashes = {r["sha256"] for r in rows}
    pairs = {(r["arm"], r["sha256"]) for r in rows}
    if len(hashes) != len(set(order)) or len(pairs) != len(hashes):
        raise ValueError("build identity")
    return rows


def report(rows, metrics):
    for key in metrics:
        for arm in ("base", "new"):
            values = sorted(r[key] for r in rows if r["arm"] == arm)
            if min(values) <= 0:
                raise ValueError(key)
            print(arm, key, "median, p95, max", median(values), values[-2], values[-1])
        savings = [
            sum((1 if r["arm"] == "base" else -1) * r[key] for r in rows[i:i+4]) / 2
            for i in range(0, len(rows), 4)
        ]
        print("paired savings, positive cycles", median(savings), sum(v > 0 for v in savings))


stages = [dict(pair.split("=") for pair in row["stages"].split())
          for row in read("stages.jsonl", ["trace"] * 8)]
for k in ("pre", "replay", "write", "dir", "open", "compare", "manifest"):
    print(k, median(int(s[k]) for s in stages))
for name in ("vec", "hash", "abba"):
    print(name)
    report(read(name + ".jsonl", ORDER), ("publish_us", "rss_kib", "cpu_us"))
linux = read("linux.jsonl", ORDER * 2)
for i, keys in enumerate(("permuted", "shared")):
    print(keys)
    rows = linux[i*48:(i+1)*48]
    for row in rows:
        counts = row["counters"]
        if row["keys"] != keys or row["peak"] > 64 << 20:
            raise ValueError("fixture or memory limit")
        if any(counts[k] for k in ("oom", "oom_kill", "oom_group_kill")):
            raise ValueError("OOM")
        row["publish_us"] = int(row["output"])
        row["cpu_us"] = counts["usage_usec"]
    report(rows, ("publish_us", "peak", "cpu_us"))
