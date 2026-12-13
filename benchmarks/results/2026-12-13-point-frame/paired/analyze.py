"""Check the captured probe report and compare process medians in microseconds."""
import json
from pathlib import Path
from statistics import median

header, *runs = map(json.loads, Path(__file__).with_name("paired.jsonl").read_text().splitlines())
assert header["server"] == "24a761e05d7d1634dfa76e8a11228ca3a3326503179f3d298adfd264c9b023b0"
assert header["sdk"] == "51e063a40361f220bfc68e62bc69f43bc3bb6263d21261b0a445fc06f281b949"
assert len(runs) == 12
total = 0
for profile in ("ordinary", "economy"):
    for width, count in (("64", 4000), ("4096", 4000), ("65536", 512)):
        cells = []
        for i, run in enumerate(runs):
            first, second = ("new", "old") if i % 2 else ("old", "new")
            assert run["order"] == [first, second, second, first]
            cell = run[profile][width]
            for arm in ("old", "new"):
                x = cell[arm]
                assert x["n"] == count and 0 < x["p50_us"] <= x["p99_us"] <= x["max_us"]
                total += x["n"]
            cells.append(cell)
        for metric in ("p50_us", "p99_us"):
            old, new = ([x[arm][metric] for x in cells] for arm in ("old", "new"))
            wins = sum(b < a for a, b in zip(old, new))
            changes = [100 * (b / a - 1) for a, b in zip(old, new)]
            print(profile, width, metric, f"{median(old):.2f} → {median(new):.2f}",
                  f"{wins}/12, median paired change old/new first",
                  f"{median(changes[::2]):+.2f}% / {median(changes[1::2]):+.2f}%")
print(total, "timed GETs")
