"""Validate and summarize the ordered Linux readback trials."""
import gzip
import json
from pathlib import Path
from statistics import median


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def summary(rows, name, metric):
    pairs = [(metric(a), metric(b)) for a, b in rows]
    changes = [100 * (b / a - 1) for a, b in pairs]
    print(name, *(round(median(x), 3) for x in zip(*pairs)),
          round(median(changes), 2), sum(b < a for a, b in pairs))


with gzip.open("rows.json.gz", "rt") as raw:
    report = json.load(raw)
inputs = dict(reversed(line.split()) for line in Path("inputs.sha256").read_text().splitlines())
for field, path in [("servers", "target/release/emda-server"), ("sdk_sha256", "sdk/python/emda_db.py")]:
    require(report[field] == dict.fromkeys("AB", inputs[path]), field)
for event in ("oom", "oom_kill"):
    require(int(report["memory_events"][event]) == 0, event)
rows = report["results"]
require(len(rows) == 48, "trial count")
for offset, (size, trigger) in enumerate([(64, 1024), (4096, 1017)]):
    pairs = []
    for i in range(12):
        start = offset * 24 + i * 2
        left, right = rows[start:start+2]
        order = "AB" if i % 4 in (0, 3) else "BA"
        require(left["arm"] + right["arm"] == order, "arm order")
        for row in (left, right):
            require(row["profile"] == "economy" and row["pair"] == i, "pair")
            require(row["bytes_per_value"] == size and row["trigger"] == trigger, "shape")
            require(row["verified"] == 16384 and row["width"] == 16, "verification")
            samples = sorted(row["commit_ns"])
            require(row["requests"] == len(samples) == 1024 and min(samples) > 0, "samples")
            require(row["request_p99_us"] == samples[1013] / 1000, "p99")
            require(row["keys_s"] == round(16384e9 / row["wall_ns"], 1), "rate")
        pairs.append((left, right) if order == "AB" else (right, left))
    print(size, "bytes, A B paired-percent B-lower")
    summary(pairs, "publish-ms", lambda r: r["commit_ns"][trigger-1] / 1e6)
    summary(pairs, "publish-cpu-ms", lambda r: r["publish_cpu"] / 1e6)
    summary(pairs, "loop-cpu-ms", lambda r: r["cpu_ns"] / 1e6)
    summary(pairs, "keys/s", lambda r: r["keys_s"])
    summary(pairs, "p99-ms", lambda r: r["request_p99_us"] / 1000)
    summary(pairs, "first-ms", lambda r: r["first_ns"] / 1e6)
    summary(pairs, "peak-MiB", lambda r: r["server_peak_kib"] / 1024)
