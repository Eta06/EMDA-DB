"""Validate the paired publication experiments, then compare C to A."""
import gzip
import json
from statistics import median


def require(test):
    if not test:
        raise ValueError("inconsistent or incomplete trials")


def summarize(name, expected):
    with gzip.open(name + ".jsonl.gz", "rt") as f:
        header = json.loads(next(f))
        rows = list(map(json.loads, f))
    require(header["cpus"] == [2, 3])
    require([(r["pair"], r["arm"]) for r in rows] == [
        (p, arm) for p, order in enumerate(["AC","CA","CA","AC"] * 2) for arm in order
    ])
    groups = {arm: [] for arm in "AC"}
    for r in rows:
        arm = r["arm"]
        require(r["profile"] == "economy" and r["verified"] == expected)
        require(r["bytes_per_value"] == 4096 and r["width"] == 16)
        require(r["cgroup"]["oom"] == r["cgroup"]["oom_kill"] == 0)
        s = r["commit_ns"]
        require(len(s) == r["requests"] == 3200 and min(s) > 0)
        require(all(sum(s[i:i+800]) <= r["wall_ns"] for i in range(0, 3200, 800)))
        require(r["cpu_ns"] > 0 and r["cache"][0] > 0 and r["cache"][2] == 0)
        require(round(51200e9 / r["wall_ns"], 1) == r["keys_s"])
        require(r["request_p99_us"] == sorted(s)[3167] / 1000)
        require(r["request_max_us"] == max(s) / 1000)
        require(r["killed"] == -9 and r["first_read_ns"] > 0)
        require(min(r["server_peak_kib"], r["restart_peak_kib"]) > 0)
        require(r["tail"] + r["merged_end"] == 58 + 3200 * 66042)
        if arm == "A":
            require(not r["event"] and r["merged_end"] == 58 + 3048 * 66042)
        else:
            require(len(r["event"]) <= 3)
            fallbacks = 3 - len(r["event"])
            end = 28
            for event in r["event"]:
                if event == "OVERLAP stale":
                    fallbacks += 1
                    continue
                tag, early, extra = event.split()
                require(tag == "OVERLAP" and 56 << 20 <= int(early) <= 64 << 20)
                require(0 <= int(extra) <= (64 << 20) - int(early))
                end += int(early) + int(extra)
            if fallbacks:
                print(name, r["pair"], "foreground fallbacks", fallbacks)
                end += 1016 * 66042 * fallbacks + (30 if (end - 28) % 66042 == 0 else 0)
            require(end == r["merged_end"])
        groups[arm].append(dict(
            above_50_ms=sum(v>50_000_000 for v in s),
            max_ms=max(s) / 1e6, p999_ms=sorted(s)[3196] / 1e6,
            p99_ms=sorted(s)[3167] / 1e6, median_ms=median(s) / 1e6,
            keys_s=r["keys_s"], server_ms=r["cpu_ns"] / 1e6,
            peak_mib=r["server_peak_kib"] / 1024,
            restart_peak_mib=r["restart_peak_kib"] / 1024,
            tail_mib=r["tail"] / 2**20, restart_ms=r["first_read_ns"] / 1e6,
            write_restart_ms=(r["wall_ns"] + r["first_read_ns"]) / 1e6,
        ))
    print(name, "medians A/C, paired C vs A")
    for k in groups["A"][0]:
        x, z = ([r[k] for r in groups[a]] for a in "AC")
        print(k, *(round(median(g), 3) for g in (x, z)), end="")
        ratios = [100 * (c / v - 1) for v, c in zip(x, z) if v]
        delta = f"{median(ratios):+.2f}%" if len(ratios) == len(x) else "n/a"
        print(f" {delta} lower {sum(c < v for v, c in zip(x, z))}")
    return header


require(summarize("wide", 51200) == summarize("hot", 256))
