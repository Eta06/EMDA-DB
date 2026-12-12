"""Summarize the paired GET latency, throughput and client CPU costs."""
import json
from pathlib import Path
from statistics import median

cases = [(64, 4096), (1024, 4096), (16384, 1024), (65536, 512)]
profiles = ("ordinary", "economy")
arms = dict(A=(0, 0), B=(1, 0), C=(0, 1), D=(1, 1))
orders = ("ABDC", "BCAD", "CDBA", "DACB") * 2
expected = [(pair, a, p, size, n) for pair, order in enumerate(orders)
            for a in order for p in profiles for size, n in cases]
rows = {}
builds = {}
lines = Path(__file__).with_name("raw.jsonl").read_text().splitlines()
for text, key in zip(lines, expected, strict=True):
    r = json.loads(text)
    if tuple(r[k] for k in ("pair", "label", "profile", "size", "count")) != key:
        raise ValueError("unexpected arm order or sample count")
    if not 0 < r["p50_ns"] <= r["p99_ns"] <= r["max_ns"] <= r["wall_ns"] or r["driver_cpu_ns"] <= 0:
        raise ValueError("invalid measurement")
    for kind, version in zip(("binary", "sdk"), arms[r["label"]]):
        if r[kind] != builds.setdefault((kind, version), r[kind]):
            raise ValueError("build changed inside the series")
    rows[key[:-1]] = r
if len(set(builds.values())) != 4:
    raise ValueError("expected four distinct digests")

print("| Profile | Bytes | A ops/s | B vs A | C vs A | D vs A | D ops/s | p99 µs A → D | Driver CPU D vs A |")
print("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
for p in profiles:
    for size, n in cases:
        def series(a, metric):
            return [rows[i, a, p, size][metric] for i in range(len(orders))]

        def rate(a):
            return median(n * 1e9 / v for v in series(a, "wall_ns"))

        def delta(a):
            return median(100 * (base / t - 1) for base, t in
                          zip(series("A", "wall_ns"), series(a, "wall_ns")))

        def p99(a):
            return median(series(a, "p99_ns")) / 1000

        cpu = median(100 * (y / x - 1) for x, y in
                     zip(series("A", "driver_cpu_ns"), series("D", "driver_cpu_ns")))
        print(f"| {p} | {size} | {rate('A'):.0f} | {delta('B'):+.1f}% | {delta('C'):+.1f}% "
              f"| {delta('D'):+.1f}% | {rate('D'):.0f} | {p99('A'):.1f} → {p99('D'):.1f} | {cpu:+.1f}% |")
