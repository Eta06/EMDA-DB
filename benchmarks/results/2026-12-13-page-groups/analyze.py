"""Validate the 4 KiB page experiment and recompute medians."""
from collections import defaultdict
from pathlib import Path
import json
from statistics import median

BINARY = "88457ef88adc3381089dd906f1cdcc83f63c308c2296ced341fdcba32d3f846c"
ADVISED = "54531c4087fcb0cb93d665fe290b502e9ab970b4031a0c6047cf002590804b66"
SPLIT = "ccfd506093c25abce2d82c9e86f3c0ac3cefe90a766837dcd2fa8d334624b92b"
ENGINES = {"R": "economy-inline", "A": "economy", "B": "economy-inline", "C": "economy-inline", "D": "sqlite", "E": "sqlite"}
BLOCKS = {"R": 47363, "A": 1039, "B": 24391, "C": 47363}
MIB = 2**20


def require(ok, what):
    if not ok:
        raise ValueError(what)


def ios(line):
    device, *fields = line.split()
    require(device == "254:0" and len(line.splitlines()) == 1, "device")
    return int(dict(field.split("=") for field in fields)["rios"])


def rows(name, orders, phase):
    data = Path(__file__).with_name(name + ".jsonl").read_text().splitlines()
    if name in ("compact", "reread", "split"):
        require(len(data) == 2 * sum(map(len, orders)), name)
        data = [line for line in data if json.loads(line)["phase"] == phase]
    binary = ADVISED if name in ("reread", "paired") else BINARY
    if name == "split":
        binary = SPLIT
    expected = [(i, arm) for i, order in enumerate(orders) for arm in order]
    require(len(data) == len(expected), name)
    for line, (trial, arm) in zip(data, expected):
        row = json.loads(line)
        require((row["arm"], row["trial"], row["sha256"]) == (arm, trial, binary), "order")
        require(0 < row["peak_bytes"] <= 64 * MIB, "peak")
        require(all(row["events"][k] == 0 for k in ("oom", "oom_kill", "oom_group_kill")), "oom")
        yield arm, row


def check_layout(arm, info):
    if arm in BLOCKS:
        require(int(info["blocks"]) == BLOCKS[arm], "layout")
        if arm in "BCR":
            require(int(info["effective_block_bytes"]) == 4096 and
                    float(info["cached_mib"]) == 0 and int(info["cache_hits"]) == 0, "cache")


def summarize(groups):
    for arm, samples in sorted(groups.items()):
        print(arm, {k: round(median(s[k] for s in samples), 4) for k in samples[0]})


def report(point_file, point_orders, scan_file, scan_orders):
    points = defaultdict(list)
    for arm, row in rows(point_file, point_orders, "read-stream"):
        require((row["engine"], row["limit_mib"], row["keys"], row["page_size"]) ==
                (ENGINES[arm], 64, 1000000, 4096), "configuration")
        require(row["before_pages"] and not any(f["resident"] for f in row["before_pages"].values()),
                "eviction")
        if arm in ("D", "E"):
            require(row["before_pages"]["kv.sqlite"]["bytes"] ==
                    (89141248 if arm == "E" else 99119104), "SQLite layout")
        if arm in ("B", "C", "R"):
            require(row["before_pages"]["store/index.checkpoint"]["bytes"] == 98000100, "inline")
        warm, p = row["passes"]
        require([(s["pass"], s["verified"]) for s in (warm, p)] ==
                [("warmup", 60000), ("continued", 60000)], "verification")
        check_layout(arm, dict(field.split("=") for field in p["cache"].split()))
        points[arm].append(dict(ops=p["ops_s"], p50=p["p50_us"], p99=p["p99_us"],
                                reads=(ios(p["io_after"]) - ios(p["io_before"])) / 60000,
                                mib=p["read_bytes"] / MIB, rss=p["memory"]["rss_kib"] / 1024,
                                cpu_ticks=p["cpu_ticks"], opening=row["open_s"],
                                total=row["open_s"] + warm["elapsed_s"] + p["elapsed_s"]))
    summarize(points)
    if not scan_file:
        return
    scans = defaultdict(list)
    for arm, row in rows(scan_file, scan_orders, "scan"):
        r = row["result"]
        require(r["phase"] == "scan" and r["engine"] == ENGINES[arm] and
                int(r["scanned"]) == 1000000, "scan")
        require(r["sha256"] == "00b24bcb45cd154b76d0e3a763444996ac05a1591955f3933442cb0338d6afbc", "digest")
        check_layout(arm, r)
        scans[arm].append(dict(seconds=float(r["seconds"]), mib=float(r["disk_read_mib"])))
    summarize(scans)


if __name__ == "__main__":
    report("stream", ("ABDC", "BCAD", "CDBA", "DACB"),
           "scan", ("BCD", "CDB", "DBC", "DCB", "CBD", "BDC"))
    pairs = ("CE", "EC", "EC", "CE", "CE", "EC")
    report("compact", pairs, "compact", pairs)
    order = "CRRCCRRCCRRC"
    report("reread", order, "reread", order)
    report("paired", "REERREERREER", None, None)
    orders = ("CRE", "REC", "ECR", "ERC", "RCE", "CER")
    report("split", orders, "split", orders)
