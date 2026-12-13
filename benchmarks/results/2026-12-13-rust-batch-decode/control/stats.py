"""Validate both orders and compare paired process medians."""
from pathlib import Path
import sys
from statistics import median

rows = iter(Path(sys.argv[1]).read_text().splitlines())
for profile in ("local", "ordinary", "economy"):
    pairs = []
    for trial in range(12):
        values = {"a": [], "b": []}
        for i, arm in enumerate("baababba" if trial % 2 else "abbabaab"):
            labels = next(rows).split()
            if labels[:4] != [profile, str(trial), str(i), arm]:
                raise ValueError(labels)
            ns = tuple(map(int, labels[4:]))
            if len(ns) != (1 if profile == "local" else 3) or min(ns) <= 0 or (len(ns) == 3 and ns[2] < ns[1]):
                raise ValueError(labels)
            values[arm].append(ns)
        pairs.append(tuple(tuple(map(median, zip(*values[arm]))) for arm in "ab"))
    for j, metric in enumerate(("mean",) if profile == "local" else ("mean", "p50", "p99")):
        old, new = zip(*[(a[j], b[j]) for a, b in pairs])
        changes = [100 * (b / a - 1) for a, b in zip(old, new)]
        print(profile, metric, median(old), median(new), round(median(changes), 2),
              sum(x < 0 for x in changes), "of 12 faster")
if next(rows, None) is not None:
    raise ValueError("unexpected extra output")
