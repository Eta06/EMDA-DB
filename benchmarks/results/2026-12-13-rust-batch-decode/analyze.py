"""Validate ABBA/BAAB measurements and print medians of process results."""
from collections import defaultdict
from pathlib import Path
from statistics import median

def read():
    for file in ("trials.txt", "reverse.txt"):
        for line in Path(file).read_text().splitlines():
            yield file, line
rows = iter(read())
all_results = defaultdict(list)
for file in ("trials.txt", "reverse.txt"):
    for profile in ("ordinary", "economy"):
        results = defaultdict(list)
        for arm in "abbabaab":
            for shape in [(64, 1, 2000), (64, 64, 1000), (1984, 64, 400), (32512, 4, 400)]:
                actual_file, line = next(rows)
                p, a, size, count, calls, mean, p50, p99 = line.split()
                if actual_file != file:
                    raise ValueError("missing measurements")
                if (p, a) != (profile, arm) or tuple(map(int, (size, count, calls))) != shape:
                    raise ValueError("unexpected trial")
                if not (0 < int(p50) <= int(p99) and 0 < int(mean)):
                    raise ValueError("invalid nanoseconds")
                client = arm if file == "trials.txt" else {"a":"b", "b":"a"}[arm]
                values = tuple(map(int, (mean, p50, p99)))
                results[shape, client].append(values)
                all_results[profile, shape, client].append(values)
        for shape, arm in results:
            if arm == "a":
                a, b = [[median(values) for values in zip(*results[shape, key])] for key in "ab"]
                print(file, profile, shape, a, b, round(100 * (b[0] / a[0] - 1), 1))
if next(rows, None) is not None:
    raise ValueError("extra measurements")

for profile, shape, arm in all_results:
    if arm == "a":
        a, b = [[median(values) for values in zip(*all_results[profile, shape, key])] for key in "ab"]
        print("combined", profile, shape, a, b, round(100 * (b[0] / a[0] - 1), 1))

# Separate order control. The smallest request now follows all larger batches.
lines = iter(Path("last.txt").read_text().splitlines())
for profile in ("ordinary", "economy"):
    results = defaultdict(list)
    for arm in "abbabaab":
        for shape in [(64, 64, 1000), (1984, 64, 400), (32512, 4, 400), (64, 1, 2000)]:
            p, a, size, count, calls, mean, p50, p99 = next(lines).split()
            if (p, a) != (profile, arm) or tuple(map(int, (size, count, calls))) != shape:
                raise ValueError("unexpected order control")
            if not (0 < int(p50) <= int(p99) and 0 < int(mean)):
                raise ValueError("invalid nanoseconds")
            results[shape, arm].append(int(mean))
    for shape, arm in results:
        if arm == "a":
            a, b = (median(results[shape, key]) for key in "ab")
            print("last", profile, shape, a, b, round(100 * (b / a - 1), 1))
if next(lines, None) is not None:
    raise ValueError("extra control measurements")
