"""Verify run structure and report paired deltas for publication overlap."""
import gzip
import json
from statistics import median


def require(test):
    if not test:
        raise ValueError("inconsistent or incomplete trials")


def summarize(name, expected, cycles=1):
    n = 1024 if cycles == 1 else 3200
    with gzip.open(name + ".jsonl.gz", "rt") as f:
        header = json.loads(next(f))
        rows = list(map(json.loads, f))
    require(header["cpus"] == [2, 3])
    require([(r["pair"], r["arm"]) for r in rows] == [
        (p, arm) for p, order in enumerate(["AB", "BA", "BA", "AB"] * (2 if cycles == 1 else 1)) for arm in order
    ])
    stats = {"A": [], "B": []}
    late = []
    for r in rows:
        a = r["arm"]
        require(r["profile"] == "economy" and r["verified"] == expected)
        require(r["bytes_per_value"] == 4096 and r["width"] == 16)
        require(r["cgroup"]["oom"] == r["cgroup"]["oom_kill"] == 0)
        s = r["commit_ns"]
        require(len(s) == r["requests"] == n and min(s) > 0)
        require(sum(s) <= r["wall_ns"] and r["cpu_ns"] > 0)
        require(round(n * 16e9 / r["wall_ns"], 1) == r["keys_s"])
        require(r["request_p99_us"] == sorted(s)[(99*n-1)//100] / 1000)
        require(r["request_max_us"] == max(s) / 1000)
        if cycles == 3:
            require(168 << 20 <= r["merged_end"] < 193 << 20)
            events = r["event"]
        else:
            events = [] if r["event"] is None else [r["event"]]
        require(len(events) == (cycles if a == "B" else 0))
        for event in events:
            if event == "OVERLAP stale":
                print(name, "stale", r["pair"])
                continue
            tag, early, extra = event.split()
            require(tag == "OVERLAP" and 56 << 20 <= int(early) <= 64 << 20)
            require(0 <= int(extra) <= (64 << 20) - int(early))
            late.append(int(extra) / 2**20)
        stats[a].append(dict(
            max_ms=max(s) / 1e6, p999_ms=sorted(s)[(999*n-1)//1000] / 1e6,
            p99_ms=sorted(s)[(99*n-1)//100] / 1e6, median_ms=median(s) / 1e6,
            keys_s=r["keys_s"], server_ms=r["cpu_ns"] / 1e6,
            peak_mib=r["server_peak_kib"] / 1024,
            last_128_ms=sum(s[-128:]) / 1e6,
        ))
    print(name, "late MiB", late)
    for k in stats["A"][0]:
        x, y = ([r[k] for r in stats[a]] for a in "AB")
        ratios = [100 * (b / a - 1) for a, b in zip(x, y)]
        print(f"{k} {median(x):.3f} {median(y):.3f} {median(ratios):+.2f}% lower {sum(v < 0 for v in ratios)}")
    return header


base = summarize("insert", 16384)
require(base == summarize("overwrite", 256))
require(base == summarize("wide", 51200, 3))
require(base == summarize("hot", 256, 3))
