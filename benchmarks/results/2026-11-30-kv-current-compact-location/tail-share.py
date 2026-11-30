"""Explain how observed long writes contribute to the Pi run windows."""
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import sys

raw_path, summary_path = map(Path, sys.argv[1:])
raw = raw_path.read_bytes()
summary = json.loads(summary_path.read_bytes())
assert sha256(raw).hexdigest() == summary["raw_sha256"]
matrix = json.loads(raw)
assert len(matrix["cases"]) == summary["case_count"] == 105
assert sum(case["result"]["verified_after_reopen"] for case in matrix["cases"]) == 700_000
groups = defaultdict(list)
for case in matrix["cases"]:
    clients, engine = case["clients"], case["variant"]
    if clients not in (3, 16):
        continue
    samples = case["result"]["samples_ns"]
    writes_ns = [sum(row) for row in samples]
    long = [n for row in samples for n in row if n > 20_000_000]
    assert len(samples) == clients and all(len(row) == 1000 for row in samples)
    groups[clients, engine].append((len(long), sum(long), sum(writes_ns),
                                    max(writes_ns) / min(writes_ns), max(map(max, samples))))

labels = {"emda": "Current EMDA", "candidate": "Compact candidate", "sqlite": "SQLite",
          "lmdb": "LMDB", "redis": "Redis TCP client"}
print("| Clients | Build | Writes >20 ms | Share of write time in those writes | Median longest / shortest client write time | Maximum write |")
print("| ---: | --- | ---: | ---: | ---: | ---: |")
for clients in (3, 16):
    for engine, label in labels.items():
        rows = groups[clients, engine]
        assert len(rows) == 7
        count, long_ns, total_ns, skew, maximum = zip(*rows)
        print(f"| {clients} | {label} | {sum(count):,} | {sum(long_ns) / sum(total_ns):.1%} | "
              f"{median(skew):.2f}× | {max(maximum) / 1e6:,.2f} ms |")
