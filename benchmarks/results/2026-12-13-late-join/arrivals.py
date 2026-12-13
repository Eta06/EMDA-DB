"""Verify the TLS measurements before computing per-drain coverage."""
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "2026-12-13-tls-gather/mixed"))
from verify_mixed import verify


def coverage(row, binary, pattern, clients):
    verify(row, pattern, 0, clients * 1000, clients=clients)
    g = row["stats"]["GATHER_STATS"]
    if row["binary"] != binary or g["waits"] or len(g["by_us"]) != 2:
        raise ValueError("unexpected binary, policy or rank count")
    n = row["syncs"]
    later = g["later"]
    if not 0 <= later < row["writes"] or clients == 1 and (later or n != row["writes"]):
        raise ValueError("invalid arrival count")
    for counts in g["by_us"]:
        if (len(counts) != 5 or sorted(counts) != counts
                or any(type(v) is not int or not 0 <= v < n for v in counts)):
            raise ValueError("invalid buckets")
    for a, b in zip(*g["by_us"]):
        if b > a or a + b > later:
            raise ValueError("invalid rank")
    return [f"{a/n:.1%} / {b/n:.1%}" for a, b in zip(*g["by_us"])]


def main():
    binary = (HERE / "binary.sha").read_text().split()[0]
    print("| Pattern | Clients | Drains | 100 µs | 150 µs | 200 µs | 250 µs | 300 µs |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|")
    totals = dict.fromkeys(("writes", "reads_verified", "final_live", "final_absent"), 0)
    for pattern, clients, count in (("steady", 4, 3), ("burst", 4, 1), ("depart", 4, 1), ("steady", 1, 1)):
        rows = (HERE / f"{pattern}-{clients}.jsonl").read_text().splitlines()
        if len(rows) != count:
            raise ValueError("missing or extra trials")
        for line in rows:
            row = json.loads(line)
            cells = coverage(row, binary, pattern, clients)
            print(f"| {pattern} | {clients} | {row['syncs']} |", " | ".join(cells), "|")
            for key in totals:
                totals[key] += row[key]
    print()
    print(", ".join(f"{k} {v:,}" for k, v in totals.items()))


if __name__ == "__main__":
    main()
