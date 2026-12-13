"""Regenerate medians and paired wins for the three matched TLS runs."""
import argparse
import json
from pathlib import Path
from statistics import median

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--linux", action="store_true")
args = parser.parse_args()
pattern = "linux-point-*.json" if args.linux else "point-wire*.json"
runs = [json.loads(path.read_text()) for path in sorted(Path(__file__).parent.glob(pattern))]
metrics = ["p50_us", "p99_us"]
if not args.linux:
    metrics.insert(0, "server_cpu_us_per_get")
assert len(runs) == 3
assert all(run["host"].startswith("Linux" if args.linux else "macOS") for run in runs)
assert len(set(runs[0]["sha256"].values())) == 2
for run in runs:
    assert [list(pair) for pair in run["pairs"]] == [["before", "after"], ["after", "before"]] * 2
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
                assert 0 < row["p50_us"] <= row["p99_us"] <= row["max_us"]
                if not args.linux:
                    cpu = row["server_user_ns"] + row["server_system_ns"]
                    assert row["server_cpu_us_per_get"] == cpu / (1000 * count)
        print(profile, width, end=" ")
        for metric in metrics:
            a, b = ([row[metric] for row in arm] for arm in rows)
            x, y = median(a), median(b)
            wins = sum(j < k for j, k in zip(b, a))
            print(f"{x:.2f} → {y:.2f} ({100*(y/x-1):+.1f}%, {wins}/12)", end=" ")
        print()
