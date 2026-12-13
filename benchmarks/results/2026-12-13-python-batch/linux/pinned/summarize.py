"""Report medians of matched session differences. Negative changes cost less."""
import json
import math
from pathlib import Path
from statistics import median
import sys


def table(path):
    with path.open() as stream:
        meta = json.loads(next(stream))
        rows = [json.loads(line) for line in stream]
    assert meta["server_cpu"] == 4 and meta["client_cpu"] == 6
    assert len(rows) == 48
    for profile in ("ordinary", "economy"):
        by_arm = {(r["pair"], r["arm"]): r for r in rows if r["profile"] == profile}
        line = [path.stem, profile]
        for metric in ("mean", "p99", "cpu"):
            changes = []
            for i in range(12):
                a, b = (by_arm[i, arm] for arm in "AB")
                for sample in (a, b):
                    assert sample["order"] == ("BA" if i % 2 else "AB")
                    assert sample["count"] == 2000
                    assert 0 < sample[metric] and math.isfinite(sample[metric])
                changes.append(100 * (b[metric] / a[metric] - 1))
            line.append(f"{median(changes):+.1f}% ({sum(c < 0 for c in changes)}/12)")
        print("| " + " | ".join(line) + " |")


if __name__ == "__main__":
    print("| File | Profile | Mean time | p99 time | Client CPU |")
    print("|---|---|---:|---:|---:|")
    for filename in sys.argv[1:]:
        table(Path(filename))
