"""Check the trial order and summarize six runs of the batch frame probe."""
from pathlib import Path
from statistics import median
import subprocess
import sys

here = Path(__file__).resolve().parent
analyze = here.parent / "2026-12-13-batch-frame/analyze.py"
groups = {}
for run in range(1, 7):
    path = here / f"{run}.txt"
    subprocess.run([sys.executable, analyze, path], stdout=subprocess.DEVNULL, check=True)
    for line in path.read_text().splitlines():
        trial, profile, arm, size, count, calls, mean, p50, p99 = line.split()
        key = (profile, count, size)
        samples = groups.setdefault(key, {"a": [], "b": []})
        samples[arm].append(tuple(map(int, (mean, p50, p99))))

print("profile keys bytes | mean A/B | p50 A/B | p99 A/B | mean wins /48")
for shape, samples in groups.items():
    a, b = samples["a"], samples["b"]
    values = [median(row[i] for row in group) for i in range(3) for group in (a, b)]
    wins = sum(new[0] < old[0] for old, new in zip(a, b, strict=True))
    print(*shape, *(f"{value / 1000:.3f}" for value in values), wins)
