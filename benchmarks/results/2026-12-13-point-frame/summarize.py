"""Regenerate medians and paired wins for the three matched TLS runs."""
import json
from pathlib import Path
from statistics import median

runs = [json.loads(path.read_text()) for path in sorted(Path(__file__).parent.glob("point-wire*.json"))]
assert len(runs) == 3
assert all(run["sha256"] == runs[0]["sha256"] for run in runs)
assert all(set(run["sdk_sha256"].values()) == {runs[0]["sdk_sha256"]["before"]} for run in runs)
pairs = [pair for run in runs for pair in run["pairs"]]
assert len(pairs) == 12
for profile in ("ordinary", "economy"):
    for i, (width, count) in enumerate(((64, 2048), (4096, 1024), (65536, 768))):
        rows = [[pair[arm][profile][i] for pair in pairs] for arm in ("before", "after")]
        for arm in rows:
            for row in arm:
                assert (row["value_bytes"], row["checked"]) == (width, count)
                assert row["server_cpu_us_per_get"] == (row["server_user_ns"] + row["server_system_ns"]) / (1000 * count)
        print(profile, width, end=" ")
        for metric in ("server_cpu_us_per_get", "p50_us", "p99_us"):
            a, b = ([row[metric] for row in arm] for arm in rows)
            x, y = median(a), median(b)
            wins = sum(j < k for j, k in zip(b, a))
            print(f"{x:.2f} → {y:.2f} ({100*(y/x-1):+.1f}%, {wins}/12)", end=" ")
        print()
