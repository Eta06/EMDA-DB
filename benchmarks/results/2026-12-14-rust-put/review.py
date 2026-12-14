"""Check frame identity and summarize four ABBA cycles."""
from pathlib import Path
from statistics import median

cells = {}
for line in Path("results.txt").read_text().splitlines():
    arm, width, size, length, count, digest, ns = line.split()
    identity = length, count, digest
    first, order, times = cells.setdefault(
        (width, size), (identity, [], {"A": [], "B": []})
    )
    if identity != first:
        raise ValueError("frame mismatch")
    order.append(arm)
    times[arm].append(int(ns))
if len(cells) != 9:
    raise ValueError("incomplete matrix")
for (width, size), (_, order, times) in cells.items():
    if "".join(order) != "ABBA" * 4:
        raise ValueError("incomplete or unordered run")
    a, b = map(median, (times["A"], times["B"]))
    print(f"| {width} | {size} | {a:g} | {b:g} | {100 * (b/a - 1):+.1f}% |")
