"""Check trial identities, order, workload sizes and results before printing medians."""
import json
from pathlib import Path
import re
from statistics import median

rows = [json.loads(line) for line in Path(__file__).with_name("trials.jsonl").read_text().splitlines()]
order = ["base", "new", "new", "base"]
scan_hash = "00b24bcb45cd154b76d0e3a763444996ac05a1591955f3933442cb0338d6afbc"
expected = [(a, p) for a in order * 3 for p in ("read", "verify-grown", "scan")]
for a in order:
    expected.extend([("base", "prepare"), ("base", "reclaim"), (a, "maint"),
                     (a, "verify-maint"), (a, "reclaim"), (a, "verify-maint"),
                     ("new" if a == "base" else "base", "verify-maint")])
if [(r["arm"], r["phase"]) for r in rows] != expected:
    raise ValueError("incomplete or out-of-order trials")
builds = {}
for i, row in enumerate(rows):
    arm, phase = expected[i]
    if builds.setdefault(arm, row["sha256"]) != row["sha256"]:
        raise ValueError("build changed")
    text = row["output"]
    fields = dict(re.findall(r"(\w+)=([^\s\]]+)", text))
    printed = "verify" if phase.startswith("verify-") else phase
    want = dict(engine="economy-point", phase=printed)
    if phase == "reclaim":
        want["live_keys"] = "100000" if (i - 36) % 7 == 1 else "116000"
    else:
        want["keys"] = "1000000" if i < 36 else "100000"
    if phase in ("read", "scan"):
        want.update(blocks="47363", effective_block_bytes="4096", cache_hits="0")
    if phase == "scan":
        want.update(sha256=scan_hash, scanned="1000000")
    if phase == "read":
        row["warm"] = dict(re.findall(r"(\w+)=([\d.]+)", text.split(" warm[")[1]))
    if phase == "verify-grown":
        want.update(present="1000000", deleted="0", result="exact")
    if phase == "maint":
        want["ops"] = "40000"
    if phase == "verify-maint":
        want.update(present="116000", deleted="4000", result="exact")
    if not want.items() <= fields.items():
        raise ValueError((i, want, fields))
    row["fields"] = fields
if len(set(builds.values())) != 2:
    raise ValueError("expected different binaries")
print(builds)
for phase, metrics in [
    ("read", ["directory_kib", "peak_kib", "open_s", "mean_us", "p99_us"]),
    ("verify-grown", ["wall", "cpu", "peak_kib"]),
    ("scan", ["seconds", "peak_kib"]),
    ("maint", ["ops_per_s", "p99_us", "peak_kib", "rollovers"]),
]:
    for metric in metrics:
        def value(row):
            if metric in row:
                return row[metric]
            return float(row.get("warm", {}).get(metric, row["fields"][metric]))
        a, b = [median(value(r) for r in rows if r["arm"] == arm and r["phase"] == phase)
                for arm in ("base", "new")]
        print(phase, metric, round(a, 4), round(b, 4), round((b / a - 1) * 100, 2) if a else "-")
for r in rows:
    if r["phase"] == "maint":
        print(r["arm"], "ops/s, p99 and maximum us",
              *(r["fields"][k] for k in ("ops_per_s", "p99_us", "max_us")))
