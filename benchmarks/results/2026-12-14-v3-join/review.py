"""Check trial shape and compare medians of per-file percentiles."""
import gzip
import json
from statistics import median

from probe import COUNT, ORDERS, require

runs = {}
with gzip.open("rows.jsonl.gz", "rt") as stream:
    records = [json.loads(line) for line in stream]
schedule = [(i, size, arm) for i, order in enumerate(ORDERS * 2)
            for size in ((110, 4142) if i % 2 == 0 else (4142, 110)) for arm in order]
require(len({r["kernel"] for r in records}) == 1)
require(len(records) == len(schedule))
for row, key in zip(records, schedule):
    require((row["cycle"], row["size"], row["arm"]) == key)
    samples = row["ns"]
    require(len(samples) == COUNT)
    require(all(len(s) == 4 and all(type(t) is int and t >= 0 for t in s) for s in samples))
    times = sorted(sum(s) / 1000 for s in samples)
    runs[key] = [median(s[1] for s in samples)/1000, median(times),
                 times[(COUNT*99-1)//100], median(s[3] for s in samples)/1000]

print("kernel", records[0]["kernel"])
for size in (110, 4142):
    print(size, "arm, wait, p50, p99, fsync (us)")
    for arm in "ABCD":
        series = [runs[i, size, arm] for i in range(8)]
        print(arm, *(round(median(col), 1) for col in zip(*series)))
    for a, b in ("AB", "CD", "AD"):
        pairs = [(runs[i,size,a][1], runs[i,size,b][1]) for i in range(8)]
        print(b, "vs", a, "median paired p50 change %",
              round(median((y/x-1)*100 for x,y in pairs), 1),
              "faster", sum(y < x for x,y in pairs))
