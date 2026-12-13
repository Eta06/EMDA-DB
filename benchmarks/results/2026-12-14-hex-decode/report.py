"""Compare paired wall times per 16-entry request."""
import statistics
import sys
from pathlib import Path

for path in sys.argv[1:]:
    data = {}
    for row in Path(path).read_text().splitlines():
        if not row.startswith("BENCH "):
            continue
        size, run, phase, arm, count, elapsed = map(int, row.split()[1:])
        key = (size, run, phase)
        if (key in data or elapsed <= 0 or count != (5000 if size == 64 else 500)
                or arm != (0 if phase == 3 else (phase + run) % 2)):
            raise ValueError(row)
        data[key] = elapsed / count / 1000
    if len(data) != 84:
        raise ValueError("incomplete series")
    for size in (64, 4096):
        get = lambda r, p: data[size, r, p]
        print(path, size, "parse", round(statistics.median(get(r, 3) for r in range(0, 12, 2)), 3))
        for label, pairs in [
            ("parse + decode", [(get(r, r%2), get(r, 1-r%2)) for r in range(12)]),
            ("decode with clone", [(get(r, 2), get(r+1, 2)) for r in range(0, 12, 2)]),
        ]:
            a, b = (statistics.median(column) for column in zip(*pairs))
            print(label, round(a, 3), round(b, 3), round((b/a-1)*100,1), sum(y<x for x,y in pairs), len(pairs))
