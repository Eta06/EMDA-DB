"""Validate the integrated point reader's paired Linux trials and report medians."""
import json
from pathlib import Path
from statistics import median

rows = [json.loads(line) for line in Path(__file__).with_name("linux.jsonl").read_text().splitlines()]
order = "BPPBPBBP"
scan_digest = "00b24bcb45cd154b76d0e3a763444996ac05a1591955f3933442cb0338d6afbc"
if len(rows) != 16 or {r["binary"] for r in rows} != {"607b0bb029fcf0050d5b324088436dd9aec74852aa4fa9903b5ea69ce6638113"}:
    raise ValueError("expected one build and 16 trials")
print("binary", rows[0]["binary"])
for i, row in enumerate(rows):
    arm = order[i % 8]
    phase = "scan" if i < 8 else "read-stream"
    if (row["arm"], row["phase"], row["trial"]) != (arm, phase, i % 8):
        raise ValueError("trial order")
    engine, blocks = ("economy-inline", "24391") if arm == "B" else ("economy-point", "47363")
    if not 0 < row["peak_bytes"] <= 64 << 20 or any(
        row["events"][key] for key in ("oom", "oom_kill", "oom_group_kill")
    ):
        raise ValueError("memory")
    if phase == "scan":
        r = row["result"]
        if (r["engine"], r["scanned"], r["sha256"]) != (engine, "1000000", scan_digest):
            raise ValueError("scan")
        caches = [r]
    else:
        if (row["engine"], row["keys"], row["limit_mib"], row["page_size"]) != (engine, 1000000, 64, 4096):
            raise ValueError("reader")
        if not row["before_pages"] or any(f["resident"] for f in row["before_pages"].values()):
            raise ValueError("eviction")
        if [(p["pass"], p["verified"]) for p in row["passes"]] != [("warmup", 60000), ("continued", 60000)]:
            raise ValueError("incomplete reads")
        caches = [dict(v.split("=") for v in p["cache"].split()) for p in row["passes"]]
    for c in caches:
        if (c["blocks"], c["effective_block_bytes"], c["cached_mib"], c["cache_hits"]) != (blocks, "4096", "0.0", "0"):
            raise ValueError("reader layout")
for arm in "BP":
    scans = [r["result"] for r in rows[:8] if r["arm"] == arm]
    runs = [r for r in rows[8:] if r["arm"] == arm]
    passes = [r["passes"][1] for r in runs]
    print(arm, "scan s", median(float(r["seconds"]) for r in scans),
          "directory KiB", median(int(r["directory_kib"]) for r in scans),
          "open s", median(r["open_s"] for r in runs),
          "total s", median(r["open_s"] + sum(p["elapsed_s"] for p in r["passes"]) for r in runs))
    for k in ("ops_s", "p99_us", "read_bytes", "cpu_ticks"):
        print(arm, k, median(p[k] for p in passes))
    print(arm, "rss KiB", median(p["memory"]["rss_kib"] for p in passes))
    def reads(stat):
        lines = stat.strip().splitlines()
        if len(lines) != 1 or lines[0].split()[0] != "254:0":
            raise ValueError("unexpected guest block device")
        return int(dict(pair.split("=") for pair in lines[0].split()[1:])["rios"])
    print(arm, "guest requests/GET", median(
        (reads(p["io_after"]) - reads(p["io_before"])) / p["verified"] for p in passes))
    print(arm, "throughput range", min(p["ops_s"] for p in passes), max(p["ops_s"] for p in passes))
