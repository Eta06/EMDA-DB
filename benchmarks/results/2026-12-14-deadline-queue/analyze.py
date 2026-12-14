"""Check paired Linux economy batch trials and summarize nearest ranks."""
from pathlib import Path
import gzip
import json
from statistics import median
import sys


def require(condition):
    if not condition:
        raise ValueError("invalid trial data")


def trial(row, verified):
    times = row["commit_ns"]
    gates = row["gate_total_us"]
    require(row["killed"] == -9 and row["verified"] == verified)
    require(row["cache"][2] == 0 and row["profile"] == "economy")
    require(row["bytes_per_value"] == 4096 and row["width"] == 16)
    require(len(times) == len(gates) == row["requests"] == 3200)
    require(all(0 <= wait <= total for wait, total in gates))
    require(all(t > 0 for t in times))
    require(row["cgroup"]["oom"] == row["cgroup"]["oom_kill"] == 0)
    require(row["keys_s"] == round(51200e9 / row["wall_ns"], 1))
    stats = dict(keys_s=row["keys_s"], cpu_ms=row["cpu_ns"] / 1e6,
                 peak_mib=row["server_peak_kib"] / 1024)
    for name, values in [
        ("call", [t / 1e6 for t in times]),
        ("gate", [wait / 1000 for wait, _ in gates]),
        ("commit", [(total - wait) / 1000 for wait, total in gates]),
    ]:
        values.sort()
        for q in (500, 990, 999, 1000):
            stats[f"{name}_{q}"] = values[(q * len(values) - 1) // 1000]
        for ms in (25, 50):
            stats[f"{name}_over{ms}"] = sum(x > ms for x in values)
    return stats


def report(path):
    with gzip.open(path, "rt") as source:
        meta, *rows = map(json.loads, source)
    print(path, meta["server"])
    require(meta["server"] == "505b7ab894b71ab203841cea625fbe0c1f151b95b660ef62db761dbb699594e6")
    require(meta["sdk"] == "96c0f028026e21beaada34f0a5a14aad21af4273c2219cdc6b98439dd6bef098")
    series = path.parent.name
    require(series in ("processes", "threads", "threads-on", "processes-off"))
    processes = series.startswith("processes")
    replay = series in ("processes", "threads-on")
    require(meta["mib"] == (128 if processes else 64))
    require(len(rows) == (16 if series == "processes" else 8))
    require(path.name in ("overwrite.jsonl.gz", "insert.jsonl.gz"))
    require(meta["cpus"] == [2, 3] and len(rows) > 0 and len(rows) % 8 == 0)
    arms = {"A": [], "B": []}
    for n, row in enumerate(rows):
        require(row["pair"] == n // 2 and row["arm"] == "ABBABAAB"[n % 8])
        require(sum("ReplayPublished" in e for e in row["event"]) == (3 if replay else 0))
        arms[row["arm"]].append(trial(row, 256 if "overwrite" in path.name else 51200))
    for key in arms["A"][0]:
        a, b = ([r[key] for r in arm] for arm in arms.values())
        metric = sum if "_over" in key else median
        print(f"{key:16} {metric(a):10.3f} {metric(b):10.3f}   B smaller {sum(y<x for x,y in zip(a,b))}/{len(a)}")
    return {k: v for k, v in meta.items() if k != "mib"}


if __name__ == "__main__":
    results = [report(Path(f)) for f in sys.argv[1:]]
    require(results and all(r == results[0] for r in results))
