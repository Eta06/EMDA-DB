"""Validate no-wait trials and print paired comparisons. Python 3.10+."""
import json
from pathlib import Path
from statistics import median
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "2026-12-13-tls-gather/mixed"))
from verify_mixed import verify

CELLS = (("steady", 4, 3), ("burst", 4, 1), ("depart", 4, 1), ("steady", 1, 1))
METRICS = {
    "active ops/s": lambda r: r["ops_per_sec"],
    "wall ops/s": lambda r: r["ops"] / r["wall_s"],
    "syncs": lambda r: r["syncs"],
    "write p50 µs": lambda r: r["latency"]["write"]["p50_us"],
    "write p99 µs": lambda r: r["latency"]["write"]["p99_us"],
    "GET p50 µs": lambda r: r["latency"]["get"]["p50_us"],
    "GET p99 µs": lambda r: r["latency"]["get"]["p99_us"],
    "CPU µs/op": lambda r: r["resources"]["cpu_us_per_op"],
    "peak KiB": lambda r: r["resources"]["memory_peak"]/1024,
}


def validate(rows, pattern, clients, cycles, binary):
    for row, arm in zip(rows, [0, 1, 1, 0] * cycles, strict=True):
        verify(row, pattern, arm, clients * 1000, clients=clients)
        stats = row["stats"]["GATHER_STATS"]
        if row["binary"] != binary or stats["waits"] or stats["waited_us"]:
            raise ValueError("unexpected image or adaptive waiting")
        if clients == 1 and row["syncs"] != row["writes"]:
            raise ValueError("single writer sync mismatch")


def main():
    binary = (HERE / "binary.sha").read_text().split()[0]
    totals = dict.fromkeys(["writes", "reads_verified", "final_live", "final_absent"], 0)
    for pattern, clients, cycles in CELLS:
        path = HERE / f"{pattern}-{clients}.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        validate(rows, pattern, clients, cycles, binary)
        for key in totals:
            totals[key] += sum(r[key] for r in rows)
        print(f"## {pattern}, {clients} clients\n")
        print("| Metric | Default | No wait | Change | Lower in pairs |")
        print("|---|---:|---:|---:|---:|")
        pairs = [sorted(rows[i:i+2], key=lambda r: r["arm"]) for i in range(0, len(rows), 2)]
        for label, value in METRICS.items():
            a, b = (median(value(pair[j]) for pair in pairs) for j in (0, 1))
            lower = sum(value(y) < value(x) for x, y in pairs)
            print(f"| {label} | {a:.2f} | {b:.2f} | {b/a - 1:+.1%} | {lower}/{len(pairs)} |")
        print()
    print(", ".join(f"{k} {v:,}" for k, v in totals.items()))


if __name__ == "__main__":
    main()
