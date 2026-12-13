"""Check the entire matched series before calculating per-process medians."""
import json
import math
from pathlib import Path
from statistics import median
import sys

import model


def reads(stat):
    lines = stat.strip().splitlines()
    if len(lines) != 1 or lines[0].split()[0] != "254:0":
        raise ValueError("unexpected guest block device")
    return int(dict(pair.split("=") for pair in lines[0].split()[1:])["rios"])


def check(rows, binary, expected):
    kinds = {"A": "economy", "P": "economy-point", "E": "sqlite"}
    schedule = [(phase, trial, arm) for phase in ("scan", "read-stream")
                for trial, order in enumerate(("APE", "PEA", "EAP", "EPA", "PAE", "AEP"))
                for arm in order]
    if len(rows) != len(schedule) or len(bytes.fromhex(binary)) != 32:
        raise ValueError("incomplete series or invalid build digest")
    for row, (phase, trial, arm) in zip(rows, schedule):
        if (row["phase"], row["trial"], row["arm"], row["binary"]) != (phase, trial, arm, binary):
            raise ValueError("order or build mismatch")
        if not 0 < row["peak_bytes"] <= 64 << 20 or any(
            row["events"][k] != 0 for k in ("oom", "oom_kill", "oom_group_kill")
        ):
            raise ValueError("cgroup memory")
        if (row["limit_mib"], row["page_size"]) != (64, 4096):
            raise ValueError("reader configuration")
        if not row["before_pages"] or any(f["resident"] for f in row["before_pages"].values()):
            raise ValueError("eviction")
        files = {"kv.sqlite": 89141248} if arm == "E" else {
            "store/records.log": 101000028,
            "store/index.checkpoint": 34000100 if arm == "A" else 98000100,
        }
        for name, size in files.items():
            f = row["before_pages"][name]
            if f["bytes"] != size or f["pages"] != (size + 4095) // 4096:
                raise ValueError("unexpected fixture")
        if phase == "scan":
            r = row["result"]
            if (r["engine"], r["scanned"], r["sha256"]) != (kinds[arm], str(model.N), expected):
                raise ValueError("scan result")
            caches = [r]
        else:
            if (row["engine"], row["keys"], row["limit_mib"], row["page_size"]) != (kinds[arm], model.N, 64, 4096):
                raise ValueError("reader")
            if [(p["pass"], p["verified"]) for p in row["passes"]] != [("warmup", 60000), ("continued", 60000)]:
                raise ValueError("incomplete reads")
            for p in row["passes"]:
                if not (0 < p["elapsed_s"] and math.isclose(p["elapsed_s"] * p["ops_s"], 60000)
                        and 0 <= p["p50_us"] <= p["p99_us"] <= p["max_us"]
                        and reads(p["io_after"]) >= reads(p["io_before"])):
                    raise ValueError("measurement")
            caches = [dict(v.split("=") for v in p["cache"].split()) for p in row["passes"]] if arm != "E" else []
        for c in caches:
            if arm == "P" and (c["effective_block_bytes"], c["cached_mib"], c["cache_hits"]) != ("4096", "0.0", "0"):
                raise ValueError("point policy")
            if arm == "A" and (c["effective_block_bytes"], c["cached_mib"]) != ("32768", "8.0"):
                raise ValueError("default policy")


def summary(rows, arm):
    scans = [r["result"] for r in rows if r["phase"] == "scan" and r["arm"] == arm]
    runs = [r for r in rows if r["phase"] == "read-stream" and r["arm"] == arm]
    metrics = []
    for scan, run in zip(scans, runs):
        p = run["passes"][1]
        metrics.append(dict(
            scan_s=float(scan["seconds"]), open_s=run["open_s"],
            open_mib=run["open_read_bytes"] / 2**20,
            total_s=run["open_s"] + sum(x["elapsed_s"] for x in run["passes"]),
            total_mib=(run["open_read_bytes"] + sum(x["read_bytes"] for x in run["passes"])) / 2**20,
            rate=p["ops_s"], p50=p["p50_us"], p99=p["p99_us"], cpu_ticks=p["cpu_ticks"],
            read_mib=p["read_bytes"] / 2**20, requests=(reads(p["io_after"]) - reads(p["io_before"])) / 60000,
            rss_kib=p["memory"]["rss_kib"], anon_kib=p["memory"]["anonymous_kib"]))
    print(arm, {k: round(median(m[k] for m in metrics), 4) for k in metrics[0]})
    print("rates", [round(m["rate"]) for m in metrics])


if __name__ == "__main__":
    _, path, binary = sys.argv
    rows = list(map(json.loads, Path(path).read_text().splitlines()))
    check(rows, binary, model.expected())
    for arm in "APE":
        summary(rows, arm)
