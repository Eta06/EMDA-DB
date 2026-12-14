"""Check the paired live run and summarize per-launch percentiles."""
import json
from pathlib import Path
from statistics import median
import sys

path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("live.jsonl")
hashes, *rows = map(json.loads, path.read_text().splitlines())
a, b = "555dec1e", "697c0693"
if set(hashes) != {"server", a, b} or len(set(hashes.values())) != 3:
    raise ValueError("bad build identifiers")
cells = {}
for row in rows:
    key = row["profile"], row["width"], row["size"]
    if (len(row["ns"]) != 128 or row["verified"] != 129 * row["width"]
            or any(type(t) is not int or t <= 0 for t in row["ns"])):
        raise ValueError("incomplete measurements")
    samples = cells.setdefault(key, [])
    if len(samples) != row["index"] or row["rev"] != [a, b, b, a][len(samples) % 4]:
        raise ValueError("launch order mismatch")
    samples.append(sorted(row["ns"]))
if set(cells) != {(p, w, s) for p in ("ordinary", "economy")
                  for w, s in [(1, 64), (1, 65536), (64, 1024)]}:
    raise ValueError("missing cell")
for (profile, width, size), samples in cells.items():
    if len(samples) != 8:
        raise ValueError("missing launch")
    fields = []
    for idx in (63, 126):
        old, new = ([samples[i][idx] for i in indices]
                    for indices in ([0, 3, 4, 7], [1, 2, 5, 6]))
        wins = sum(x > y for x, y in zip(old, new))
        fields.append(f"{median(old)/1000:.1f} → {median(new)/1000:.1f} | {wins}/4")
    print(f"| {profile} | {width} × {size} | {' | '.join(fields)} |")
print(sum(len(row["ns"]) for row in rows), "timed requests,",
      sum(row["verified"] for row in rows), "verified values")
