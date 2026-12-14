"""Check the balanced Linux cadence experiment and summarize each arm."""
import sys
import gzip
import itertools
import json
from statistics import median


def require(ok):
    if not ok:
        raise ValueError("invalid or incomplete cadence evidence")


overwrite = sys.argv[1:] == ["overwrite"]
require(overwrite or not sys.argv[1:])
with gzip.open("overwrite.jsonl.gz" if overwrite else "rows.jsonl.gz", "rt") as stream:
    header = json.loads(next(stream))
    rows = [json.loads(line) for line in stream]
require(header["cpus"] == [2, 3])
require([(r["pair"], r["arm"]) for r in rows] == [
    (index, arm)
    for index, order in enumerate(itertools.permutations((64, 32, 16)))
    for arm in order
])
groups = {64: [], 32: [], 16: []}
for r in rows:
    arm = r["arm"]
    samples = r["commit_ns"]
    stride = 1016 * arm // 64
    events = list(range(stride + 1, 1025, stride))
    require(r["events"] == events and len(r["publish_cpu"]) == len(events))
    require(r["profile"] == "economy" and r["bytes_per_value"] == 4096)
    require(r["verified"] == (256 if overwrite else 16384) and r["width"] == 16)
    require(r["requests"] == len(samples) == 1024 and min(samples) > 0)
    require(r["wall_ns"] >= sum(samples) and r["cpu_ns"] > 0)
    require(r["cgroup"]["oom"] == r["cgroup"]["oom_kill"] == 0)
    require(r["keys_s"] == round(16384e9 / r["wall_ns"], 1))
    require(r["request_p99_us"] == sorted(samples)[1013] / 1000)
    require(r["request_max_us"] == max(samples) / 1000)
    other = sorted(ns for i, ns in enumerate(samples, 1) if (i - 1) % 254 or i == 1)
    require(len(other) == 1020)
    groups[arm].append(dict(
        common_p99_ms=other[(99 * len(other) - 1) // 100] / 1e6,
        max_ms=max(samples) / 1e6,
        p999_ms=sorted(samples)[1022] / 1e6,
        p99_ms=r["request_p99_us"] / 1000,
        publish_sum_ms=sum(samples[i - 1] for i in events) / 1e6,
        over_20_ms=sum(x > 20_000_000 for x in samples),
        keys_s=r["keys_s"],
        cpu_ms=r["cpu_ns"] / 1e6,
        peak_mib=r["server_peak_kib"] / 1024,
    ))

print(header["server"])
for key in groups[64][0]:
    print(key)
    for arm, group in groups.items():
        values = [r[key] for r in group]
        ratios = [100 * (x / ref[key] - 1) for x, ref in zip(values, groups[64]) if ref[key]]
        print(arm, round(median(values), 3), round(median(ratios), 2) if len(ratios) == 6 else "n/a",
              "lower", sum(x < 0 for x in ratios))
