"""Summarize paired delta readback times in microseconds."""

import sys
from collections import defaultdict
from statistics import median

groups = defaultdict(dict)
with open(sys.argv[1], encoding="ascii") as samples:
    for line in samples:
        label, count, width, pair, arm, ns = line.split()
        group = groups[int(count), int(width)]
        key = (int(pair), arm)
        if label != "sample" or key in group or int(ns) <= 0:
            raise ValueError(line)
        group[key] = int(ns)

if set(groups) != {(1024, 9), (16384, 9), (4096, 256)}:
    raise ValueError("unexpected fixtures")
for dims, data in groups.items():
    if len(data) != 32:
        raise ValueError("expected 16 pairs")
    pairs = [(data[i, "false"], data[i, "true"]) for i in range(2, 18)]
    print(
        *dims,
        *(round(median(x) / 1000, 1) for x in zip(*pairs)),
        round(median(100 * (1 - b / a) for a, b in pairs), 1),
        sum(b < a for a, b in pairs),
    )
