"""Check matched trials and report medians in the original units."""
from pathlib import Path
from statistics import median
import json

rows = list(map(json.loads, Path(__file__).with_name("results.jsonl").read_text().splitlines()))
if len(rows) != 72:
    raise ValueError("expected four groups, each with two sizes and sixteen trials")
for layout in ("regular", "inline"):
    for kib in (32, 4):
        group = [r for r in rows if (r["fixture"], r["kib"]) == (layout, kib)]
        a, b, *trials = group
        if (a["arm"], b["arm"]) != ("base", "new") or a["blocks"] != b["blocks"]:
            raise ValueError("directory layout")
        if [t["arm"] for t in trials] != ["base", "new", "new", "base"] * 4:
            raise ValueError("trial order")
        print(layout, kib, a["blocks"], a["directory_kib"], b["directory_kib"])
        for t in trials:
            if [p["phase"] for p in t["phases"]] != ["warmup", "wide", "hot"]:
                raise ValueError("missing phase")
            for phase, ref in zip(t["phases"], trials[0]["phases"]):
                if (phase["keys"] != 1000000 or phase["reads"] != 20000 or
                        phase["hits"] + phase["misses"] != 20000 or
                        phase["limit_bytes"] != 8388608 or
                        phase["active_keys"] != (64 if phase["phase"] == "hot" else 1000000)):
                    raise ValueError("workload")
                if any(phase[k] != ref[k] for k in ("hits", "misses", "cache_bytes")):
                    raise ValueError("cache mismatch")
        for metric, value in (
            ("peak KiB", lambda t: t["rss"] / 1024),
            ("CPU ms", lambda t: t["cpu"] * 1000),
            ("wide/s", lambda t: t["phases"][1]["reads_s"]),
            ("wide p99 us", lambda t: t["phases"][1]["p99_us"]),
            ("hot/s", lambda t: t["phases"][2]["reads_s"]),
            ("hot p99 us", lambda t: t["phases"][2]["p99_us"]),
        ):
            old, new = [median(value(t) for t in trials if t["arm"] == arm)
                        for arm in ("base", "new")]
            print(metric, round(old, 3), round(new, 3), round((new / old - 1) * 100, 2))
