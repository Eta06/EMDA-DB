"""Validate balanced runs, then display medians from the original records."""
from pathlib import Path
import json
from statistics import median

rows = list(map(json.loads, Path(__file__).with_name("raw.jsonl").read_text().splitlines()))
expected = [(i, a) for i, order in enumerate(("ABC", "BCA", "CAB", "CBA", "ACB", "BAC")) for a in order]
if [(r["trial"], r["arm"]) for r in rows] != expected or not (
        len({r["sha256"] for r in rows if r["arm"] in "AB"}) == 1
        and len({r["sha256"] for r in rows if r["arm"] == "C"}) == 1
        and len({r["sha256"] for r in rows}) == 2):
    raise ValueError("incomplete comparison, changed binary or unexpected order")
for r in rows:
    arm = r["arm"]
    if r["engine"] != {"A":"sqlite", "B":"economy-inline", "C":"economy-inline", "D":"economy-inline"}[arm]:
        raise ValueError("engine mismatch")
    if r["keys"] != 1000000 or r["events"]["oom"] or r["events"]["oom_kill"]:
        raise ValueError("wrong size or OOM")
    if [p["pass"] for p in r["passes"]] != ["first", "repeat"]:
        raise ValueError("missing passes")
    for p in r["passes"]:
        if p["verified"] != 20000 or abs(p["ops_s"] * p["elapsed_s"] - 20000) > 0.01:
            raise ValueError("inconsistent samples")
        if arm != "A":
            block = 4096
            if f"effective_block_bytes={block}" not in p["cache"].split():
                raise ValueError(p["cache"])

print("| Arm | Open s | Pass | GET/s | p50 µs | p99 µs | Read MiB | RSS MiB | Anon MiB |")
print("|---|---:|---|---:|---:|---:|---:|---:|---:|")
for arm in "ABC":
    subset = [r for r in rows if r["arm"] == arm]
    opened = median(r["open_s"] for r in subset)
    for idx, name in enumerate(("first", "repeat")):
        passes = [r["passes"][idx] for r in subset]
        rate, p50, p99, disk = (median(p[k] for p in passes) for k in ("ops_s", "p50_us", "p99_us", "read_bytes"))
        rss, anon = (median(p["memory"][k] for p in passes) / 1024 for k in ("rss_kib", "anonymous_kib"))
        print(f"| {arm} | {opened:.3f} | {name} | {rate:,.0f} | {p50:.1f} | {p99:.1f} | "
              f"{disk/2**20:.1f} | {rss:.2f} | {anon:.2f} |")
