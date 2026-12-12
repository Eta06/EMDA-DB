"""Check the paired runs before comparing open time and storage reads."""
import json
from pathlib import Path
from statistics import median

import sys
rows = [json.loads(line) for line in Path(__file__).with_name(sys.argv[1] if len(sys.argv)>1 else "open.jsonl").read_text().splitlines()]
if [(r["trial"], r["arm"]) for r in rows] != [(i, a) for i, seq in enumerate(("ABCD", "DCBA")) for a in seq]:
    raise ValueError("wrong order or missing trials")
if len({r["sha256"] for r in rows}) != 2 or any(
        len({r["sha256"] for r in rows if r["arm"] in arms}) != 1 for arms in ("AC", "BD")):
    raise ValueError("binary mismatch")
for r in rows:
    expected = "economy" if r["arm"] in "AB" else "economy-inline"
    if (r["keys"] != 1000000 or r["engine"] != expected or r["events"]["oom"]
            or r["events"]["oom_kill"] or r["peak_bytes"] > 64 * 1024**2
            or [(p["pass"], p["verified"]) for p in r["passes"]] != [("first", 20000), ("repeat", 20000)]):
        raise ValueError("trial failed")
print("| Arm | Open s | Open read MiB | Open + 40k s | Total read MiB | Repeat RSS MiB |")
print("|---|---:|---:|---:|---:|---:|")
for arm in "ABCD":
    group = [r for r in rows if r["arm"] == arm]
    start = median(r["open_s"] for r in group)
    disk = median(r["open_read_bytes"] for r in group) / 2**20
    elapsed = median(r["open_s"] + sum(p["elapsed_s"] for p in r["passes"]) for r in group)
    total = median(r["open_read_bytes"] + sum(p["read_bytes"] for p in r["passes"]) for r in group) / 2**20
    rss = median(r["passes"][1]["memory"]["rss_kib"] for r in group) / 1024
    print(f"| {arm} | {start:.3f} | {disk:.2f} | {elapsed:.3f} | {total:.2f} | {rss:.2f} |")
