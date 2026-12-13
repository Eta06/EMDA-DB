"""Recompute the paired comparison after verifying the full trial sequence."""
import json
import math
from pathlib import Path
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "2026-12-13-unique-stream"))
import model


def check(rows, digests, candidate):
    order = [(phase, limit, i, arm)
             for phase, limit, arms in [("scan", 64, "BDDB"), ("read-stream", 384, "BDDBDBBD"),
                                         ("read-stream", 64, "BDDBDBBDBDDB")]
             for i, arm in enumerate(arms.replace("D", candidate))]
    if len(rows) != len(order) or any(len(bytes.fromhex(d)) != 32 for d in digests.values()):
        raise ValueError("missing trials or bad digest")
    expected = model.expected()
    for row, (phase, limit, trial, arm) in zip(rows, order):
        if (row["phase"], row["limit_mib"], row["trial"], row["arm"], row["binary"]) != (
                phase, limit, trial, arm, digests[arm]):
            raise ValueError("trial configuration")
        if not 0 < row["peak_bytes"] <= limit << 20 or any(
                row["events"][k] != 0 for k in ("oom", "oom_kill", "oom_group_kill")):
            raise ValueError("memory")
        files = row["before_pages"]
        if (row["page_size"] != 4096 or files["store/records.log"]["bytes"] != 101000028
                or files["store/index.checkpoint"]["bytes"] != 98000100
                or any(f["resident"] for f in files.values())):
            raise ValueError("fixture or eviction")
        if phase == "scan":
            scan = row["result"]
            if (scan["engine"], scan["scanned"], scan["sha256"]) != ("economy-point", "1000000", expected):
                raise ValueError("scan")
            caches = [scan]
        else:
            if (row["engine"], row["keys"]) != ("economy-point", model.N):
                raise ValueError("point configuration")
            if [(p["pass"], p["verified"]) for p in row["passes"]] != [("warmup", 60000), ("continued", 60000)]:
                raise ValueError("point verification")
            for p in row["passes"]:
                if not (p["elapsed_s"] > 0 and math.isclose(p["ops_s"] * p["elapsed_s"], 60000)
                        and 0 <= p["p50_us"] <= p["p99_us"] <= p["max_us"]):
                    raise ValueError("point measurements")
            caches = [dict(v.split("=") for v in p["cache"].split()) for p in row["passes"]]
        if any((c["blocks"], c["effective_block_bytes"], c["cache_hits"], c["cached_mib"])
               != ("47363", "4096", "0", "0.0") for c in caches):
            raise ValueError("unexpected reader layout")


def metrics(r):
    first, second = r["passes"]
    return dict(open_ms=r["open_s"] * 1000, open_mib=r["open_read_bytes"] / 2**20,
                first_mib=first["read_bytes"] / 2**20, second_mib=second["read_bytes"] / 2**20,
                total_mib=(r["open_read_bytes"] + first["read_bytes"] + second["read_bytes"]) / 2**20,
                first_s=r["open_s"] + first["elapsed_s"],
                total_s=r["open_s"] + first["elapsed_s"] + second["elapsed_s"],
                rate=second["ops_s"], p99=second["p99_us"], rss_kib=second["memory"]["rss_kib"])


if __name__ == "__main__":
    _, path, baseline, *other = sys.argv
    if len(other) > 1 or baseline in other:
        raise ValueError("supply a distinct second digest only for paired.py")
    candidate = "N" if other else "D"
    data = list(map(json.loads, Path(path).read_text().splitlines()))
    check(data, {"B": baseline, candidate: other[0] if other else baseline}, candidate)
    for limit in (384, 64):
        runs = [r for r in data if r["phase"] == "read-stream" and r["limit_mib"] == limit]
        for k in metrics(runs[0]):
            a, b = [[metrics(r)[k] for r in runs if r["arm"] == arm] for arm in ("B", candidate)]
            print(limit, k, round(median(a), 4), round(median(b), 4),
                  candidate, "lower", sum(x < y for x, y in zip(b, a)), "/", len(a))
