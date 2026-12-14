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
    require(header["server"] == "7f7dce1657157d8f165e30b76010f35a4041453d9aef6a62811a2f2050360e8d")
    require(header["sdk"] == "96c0f028026e21beaada34f0a5a14aad21af4273c2219cdc6b98439dd6bef098")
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
        require(r["cpu_ns"] > 0 and r["cache"][0] == 5 and r["cache"][2] == 0)
        require(round(51200e9 / r["wall_ns"], 1) == r["keys_s"])
        require(r["request_p99_us"] == sorted(s)[3167] / 1000)
        require(r["request_max_us"] == max(s) / 1000)
        require(r["killed"] == -9 and r["first_read_ns"] > 0)
        require(min(r["server_peak_kib"], r["restart_peak_kib"]) > 0)
        require(r["tail"] + r["merged_end"] == 58 + 3200 * 66042)
        steps = [line.split(" outcome=")[1] for line in r["event"]]
        require(sum(step.startswith("Ok(Merged {") for step in steps) == 1)
        replay = [step for step in steps if not step.startswith("Ok(Merged {")]
        require(steps[-1].startswith("Ok(Merged {"))
        require((r["merged_end"] - 58) % 66042 == 0)
        published = replay.count("Ok(ReplayPublished)")
        skipped = replay.count("Ok(ReplaySkipped)")
        require(published + skipped == len(replay) <= 3)
        require(arm == "C" or not replay)
        # A foreground publication rolls over at 1,016 whole batches.
        # The first batch crossing 56 MiB is batch 890 even with warmup.
        batches = (r["merged_end"] - 58) // 66042
        require(890 * published + 1016 * (3 - published) <= batches <= 3 * 1016)
        entries = 1 + min(expected, batches * 16)
        require(steps[-1] == "Ok(Merged { inputs: 3, entries: " + str(entries) + " })")
        if arm == "C" and published != 3:
            print(name, r["pair"], "published", published, "skipped", skipped)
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
    print(name, "above 50 ms A/C", *(sum(r["above_50_ms"] for r in groups[a]) for a in "AC"))
    print(name, "worst request ms A/C", *(max(r["max_ms"] for r in groups[a]) for a in "AC"))
    print(name, "medians A/C, paired C vs A")
    for k in groups["A"][0]:
        x, z = ([r[k] for r in groups[a]] for a in "AC")
        print(k, *(round(median(g), 3) for g in (x, z)), end="")
        ratios = [100 * (c / v - 1) for v, c in zip(x, z) if v]
        delta = f"{median(ratios):+.2f}%" if len(ratios) == len(x) else "n/a"
        print(f" {delta} lower {sum(c < v for v, c in zip(x, z))}")
    return header


require(summarize("wide", 51200) == summarize("hot", 256))
