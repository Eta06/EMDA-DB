"""Verify the complete seat schedule before comparing small PUT latency."""
from collections import defaultdict
import gzip
from itertools import permutations
import json
from pathlib import Path
from statistics import mean, median
import sys


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def summarize(runs):
    orders = list(permutations("ABC"))
    require(len(runs) == len(orders), "expected six fresh launches")
    binary = runs[0]["binary"]
    sdk = {k: runs[0]["sdk"][k] for k in "AB"}
    require(sdk["A"] != sdk["B"], "same SDK in A and B")
    for digest in [binary, *sdk.values()]:
        require(len(digest) == 64 and bytes.fromhex(digest).hex() == digest, "invalid digest")
    totals = defaultdict(list)
    for trial, run in enumerate(runs):
        control = "AB"[trial % 2]
        require(run["trial"] == trial and run["binary"] == binary, "trial or binary changed")
        require(run["sdk"] == dict(sdk, C=sdk[control]), "wrong SDK or duplicate")
        rows = iter(run["rows"])
        step = 1 if trial % 2 == 0 else -1
        for profile in ("ordinary", "economy")[::step]:
            for size in (64, 1024)[::step]:
                samples = defaultdict(list)
                for i in range(600):
                    for arm in orders[(i + trial) % 6]:
                        row = next(rows, None)
                        require(row and len(row) == 6 and row[:4] == [profile, size, i, arm],
                                "incomplete or reordered trial")
                        cpu, wall = row[4:]
                        require(type(cpu) is type(wall) is int and cpu >= 0 and wall > 0,
                                "invalid timer")
                        samples[arm].append((cpu, wall))
                stats = {}
                for arm, pairs in samples.items():
                    cpu, wall = zip(*pairs)
                    # Nearest rank, ceil(.99 * 600) = 594.
                    stats[arm] = (mean(cpu) / 1000, median(wall) / 1e6, sorted(wall)[593] / 1e6)
                a, b, c = (stats[k] for k in "ABC")
                totals[profile, size].append((a, b, b[2] - a[2], c[2] - stats[control][2]))
        require(list(rows) == [], "extra measurements")
    print("Server", binary)
    print("SDKs", sdk)
    for key in sorted(totals):
        a, b, change, noise = zip(*totals[key])
        print(*key)
        for metric, name in enumerate(("CPU us", "p50 ms", "p99 ms")):
            print(name, *(round(median(x[metric] for x in group), 3) for group in (a, b)))
        for name, values in (("B-A", change), ("C-copy", noise)):
            print(name, "p99 deltas ms", [round(v, 3) for v in values],
                  "median", round(median(values), 3), "median absolute", round(median(map(abs, values)), 3))


if __name__ == "__main__":
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "control.jsonl.gz")
    with gzip.open(path, "rt") as stream:
        summarize([json.loads(line) for line in stream])
