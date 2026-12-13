"""Regenerate medians and paired wins for the matched TLS runs."""
import argparse
import json
from pathlib import Path
from statistics import median

parser = argparse.ArgumentParser(description=__doc__)
group = parser.add_mutually_exclusive_group()
group.add_argument("--linux", action="store_true")
group.add_argument("--after-soak", action="store_true")
parser.add_argument("--order", action="store_true", help="include median paired changes by first build")
args = parser.parse_args()
linux = args.linux or args.after_soak
pattern = "linux-point-*.json" if linux else "point-wire*.json"
if args.after_soak:
    pattern = "after-soak/" + pattern
runs = [json.loads(path.read_text()) for path in sorted(Path(__file__).parent.glob(pattern))]
metrics = ["p50_us", "p99_us"]
if not linux:
    metrics.insert(0, "server_cpu_us_per_get")
assert len(runs) == (6 if args.after_soak else 3)
if args.after_soak:
    baseline = json.loads(Path(__file__).with_name("linux-point-1.json").read_text())
    for run in runs:
        for field in ("sha256", "sdk_sha256", "host", "tls", "python"):
            assert run[field] == baseline[field], field
assert all(run["host"].startswith("Linux" if linux else "macOS") for run in runs)
assert len(set(runs[0]["sha256"].values())) == 2
for run in runs:
    assert [list(pair) for pair in run["pairs"]] == [["before", "after"], ["after", "before"]] * 2
assert all(run["sha256"] == runs[0]["sha256"] for run in runs)
assert all(set(run["sdk_sha256"].values()) == {runs[0]["sdk_sha256"]["before"]} for run in runs)
pairs = [pair for run in runs for pair in run["pairs"]]
assert len(pairs) == 4 * len(runs)
for profile in ("ordinary", "economy"):
    for i, (width, count) in enumerate(((64, 2048), (4096, 1024), (65536, 768))):
        rows = [[pair[arm][profile][i] for pair in pairs] for arm in ("before", "after")]
        for arm in rows:
            for row in arm:
                assert (row["value_bytes"], row["checked"]) == (width, count)
                assert 0 < row["p50_us"] <= row["p99_us"] <= row["max_us"]
                if not linux:
                    cpu = row["server_user_ns"] + row["server_system_ns"]
                    assert row["server_cpu_us_per_get"] == cpu / (1000 * count)
        print(profile, width, end=" ")
        for metric in metrics:
            a, b = ([row[metric] for row in arm] for arm in rows)
            x, y = median(a), median(b)
            wins = sum(j < k for j, k in zip(b, a))
            print(f"{x:.2f} → {y:.2f} ({100*(y/x-1):+.1f}%, {wins}/{len(pairs)})", end=" ")
            if args.order:
                changes = [100 * (j / k - 1) for j, k in zip(b, a)]
                print(f"[before-first {median(changes[::2]):+.1f}%, "
                      f"after-first {median(changes[1::2]):+.1f}%]", end=" ")
        print()
