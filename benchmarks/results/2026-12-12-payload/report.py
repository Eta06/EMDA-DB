"""Summarize paired runs from trial.py."""
import json
from pathlib import Path
from statistics import median

data = {}
binaries = {}
for line in Path(__file__).with_name("raw.jsonl").read_text().splitlines():
    row = json.loads(line)
    key = row["profile"], row["size"], row["pair"], row["label"]
    if key in data or binaries.setdefault(row["label"], row["binary"]) != row["binary"]:
        raise ValueError("duplicate row or changed server")
    data[key] = row
if len(data) != 128 or len(set(binaries.values())) != 2:
    raise ValueError("expected eight complete pairs per cell and two builds")

print("| Profile | Bytes | Old ops/s | New ops/s | Paired change | Old p99 µs | New p99 µs | Driver CPU/GET change |")
print("|---|---:|---:|---:|---:|---:|---:|---:|")
for profile in ("ordinary", "economy"):
    for size, count in [(64, 4096), (1024, 4096), (16384, 1024), (65536, 512)]:
        rates, p99, cpu = [], [], []
        for pair in range(8):
            rows = [data[profile, size, pair, label] for label in ("old", "new")]
            if any(r["count"] != count or not 0 < r["p50_ns"] <= r["p99_ns"] <= r["max_ns"] <= r["wall_ns"]
                   or r["driver_cpu_ns"] <= 0 for r in rows):
                raise ValueError("invalid count or timings")
            rates.append([count * 1e9 / r["wall_ns"] for r in rows])
            p99.append([r["p99_ns"] / 1000 for r in rows])
            cpu.append([r["driver_cpu_ns"] / count for r in rows])

        def change(values):
            return median(100 * (b / a - 1) for a, b in values)

        old, new = map(median, zip(*rates))
        a, b = map(median, zip(*p99))
        print(f"| {profile} | {size} | {old:.0f} | {new:.0f} | {change(rates):+.1f}% "
              f"| {a:.1f} | {b:.1f} | {change(cpu):+.1f}% |")
