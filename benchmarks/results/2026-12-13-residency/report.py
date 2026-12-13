"""Validate the balanced Linux experiment and print per-arm medians."""
from collections import defaultdict
import json
from pathlib import Path
from statistics import median

ORDERS = ("ABC", "BCA", "CAB", "CBA", "ACB", "BAC")
CONFIG = {"N": ("economy", 64), "R": ("economy", 64), "A": ("economy", 64), "B": ("economy", 97), "C": ("sqlite", 64)}
MIB = 1024 ** 2


def ios(line):
    # Only one disk on this host. Do not sum partition and parent counters.
    device, *counters = line.split()
    if device != "254:0" or len(line.splitlines()) != 1:
        raise ValueError(line)
    return int(dict(item.split("=") for item in counters)["rios"])


def measure(row, trial, arm):
    engine, limit = CONFIG[arm]
    if (row["trial"], row["arm"], row["engine"], row["limit_mib"], row["keys"]) != (
            trial, arm, engine, limit, 1_000_000):
        raise ValueError("unexpected experiment order or configuration")
    if any(row["events"][k] for k in ("oom", "oom_kill", "oom_group_kill")):
        raise ValueError("out of memory")
    if not 0 < row["peak_bytes"] <= limit * MIB:
        raise ValueError("invalid cgroup peak")
    before, after = row["before_pages"], row["after_pages"]
    if before.keys() != after.keys() or any(f["resident"] for f in before.values()):
        raise ValueError("fixture was not evicted")
    for name, file in after.items():
        if not 0 <= file["resident"] <= file["pages"] or file["bytes"] != before[name]["bytes"]:
            raise ValueError(name)
    warm, p = row["passes"]
    if [(part["pass"], part["verified"]) for part in (warm, p)] != [
            ("warmup", 60000), ("continued", 60000)]:
        raise ValueError("incomplete verification")
    reads = ios(p["io_after"]) - ios(p["io_before"])
    if reads <= 0:
        raise ValueError("missing device reads")
    data = after["kv.sqlite" if arm == "C" else "store/records.log"]
    return dict(index_pct=100 * after["managed.checkpoint"]["resident"] /
                after["managed.checkpoint"]["pages"] if arm != "C" else 0,
                data_mib=data["resident"] * row["page_size"] / MIB,
                rios_get=reads / p["verified"], read_mib=p["read_bytes"] / MIB,
                ops_s=p["ops_s"], p50_us=p["p50_us"], p99_us=p["p99_us"],
                rss_mib=p["memory"]["rss_kib"] / 1024, cpu_ticks=p["cpu_ticks"],
                total_s=row["open_s"] + warm["elapsed_s"] + p["elapsed_s"])


def report(filename, order):
    rows = [json.loads(line) for line in Path(__file__).with_name(filename).read_text().splitlines()]
    if len({r["sha256"] for r in rows}) != 1:
        raise ValueError("inconsistent binaries")
    groups = defaultdict(list)
    if len(rows) != len(order):
        raise ValueError("incomplete rounds")
    for row, (i, arm) in zip(rows, order):
        groups[arm].append(measure(row, i, arm))
    for arm, samples in groups.items():
        print(arm, {k: round(median(s[k] for s in samples), 4) for k in samples[0]})
    return groups


if __name__ == "__main__":
    groups = report("stream.jsonl", [(i, a) for i, trial in enumerate(ORDERS) for a in trial])
    print("Device read reductions (%) by round",
          [round(100 * (1 - b["rios_get"] / a["rios_get"]), 2)
           for a, b in zip(groups["A"], groups["B"])])
    report("advice.jsonl", list(enumerate("NRRNNRRNNRRN")))
