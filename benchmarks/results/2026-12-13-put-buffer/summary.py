"""Check the rotated decoder probes and paired TLS trials."""
from pathlib import Path
from statistics import median
import json
import sys

root = Path(__file__).parent
sizes = (16, 64, 256, 511, 512, 513, 1024, 4096, 16384, 65536, 130000)


def delta(a, b):
    return median((y / x - 1) * 100 for x, y in zip(a, b))


def probe(path):
    lines = iter(line for line in path.read_text().splitlines() if line[:1].isdigit())
    for size in sizes:
        samples = [[], [], []]
        for trial in range(12):
            for pos in range(3):
                n, r, arm, count, ns = map(int, next(lines).split())
                if ((n, r, arm) != (size, trial, (trial + pos) % 3)
                        or count != min(100000, 8 * 1024 * 1024 // n) or ns <= 0):
                    raise ValueError("unexpected probe observation")
                samples[arm].append(ns / count)
        old, borrowed, owned = samples
        print(f"| {path.stem} | {size} | {median(old):.1f} | {median(borrowed):.1f} | "
              f"{median(owned):.1f} | {delta(old, owned):+.1f}% |")
    if next(lines, None) is not None:
        raise ValueError("extra probe observation")


def tls(filename, profiles, cases, binaries):
    rows = iter(json.loads(line) for line in (root / filename).read_text().splitlines())
    cells = {}
    for trial in range(8):
        for label in (("old", "new") if trial % 2 == 0 else ("new", "old")):
            for profile in profiles:
                for size, count in cases:
                    row = next(rows)
                    if (row["binary"] != binaries.setdefault(label, row["binary"])
                            or (row["pair"], row["label"], row["profile"], row["size"], row["count"])
                            != (trial, label, profile, size, count)
                            or not 0 < row["p50_ns"] <= row["p99_ns"] <= row["max_ns"] <= row["wall_ns"]):
                        raise ValueError("unexpected TLS observation")
                    cells.setdefault((profile, size), {"old": [], "new": []})[label].append(row)
    if len(set(binaries.values())) != 2 or next(rows, None) is not None:
        raise ValueError("unexpected builds or extra rows")
    print("\n| Profile | Bytes | Old PUT/s | New PUT/s | Paired rate | Old p99 µs | New p99 µs | Paired p99 |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|")
    for (profile, size), arms in cells.items():
        a, b = ([v["count"] * 1e9 / v["wall_ns"] for v in values] for values in arms.values())
        x, y = ([v["p99_ns"] / 1000 for v in values] for values in arms.values())
        print(f"| {profile} | {size} | {median(a):.0f} | {median(b):.0f} | {delta(a,b):+.1f}% | "
              f"{median(x):.1f} | {median(y):.1f} | {delta(x,y):+.1f}% |")


if __name__ == "__main__":
    print("| Host | Bytes | Old ns | Borrowed ns | Owned ns | Paired owned vs old |")
    print("|---|---:|---:|---:|---:|---:|")
    if len(sys.argv) > 1:
        probe(Path(sys.argv[1]))
    else:
        for host in ("mac", "linux"):
            probe(root / (host + ".log"))
        binaries = {}
        small = ((64, 512), (1024, 512))
        print("\n### TLS writes")
        tls("raw.jsonl", ("ordinary", "economy"), small + ((16384, 256), (65536, 160)), binaries)
        print("\n### Separate small ordinary repeat")
        tls("repeat.jsonl", ("ordinary",), small, binaries)
