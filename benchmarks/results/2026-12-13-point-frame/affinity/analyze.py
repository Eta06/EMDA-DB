"""Check trial structure and show medians of paired percentage differences."""
import json
import math
from pathlib import Path
from statistics import median

header, *rows = map(json.loads, Path(__file__).with_name("results.jsonl").read_text().splitlines())
assert header["builds"]["before"] != header["builds"]["after"]
assert len(rows) == 32
profiles = ["ordinary", "economy"]
total = 0
for position, row in enumerate(rows):
    i = position // 2
    assert row["index"] == i and row["first"] == (i // 2) % 2
    assert [row["server_cpu"], row["client_cpu"]] == ([6, 5] if i % 2 else [5, 6])
    arms = ["before", "after"]
    assert row["arms"] == ([arms[i % 2]] * 2 if position % 2 == i % 2 else arms)
    assert list(row["profiles"]) == (profiles if i % 8 < 4 else profiles[::-1])
    for profile in profiles:
        cells = row["profiles"][profile]
        assert len(cells) == 2
        for cell in cells:
            assert cell["checked"] == 6144
            assert 0 < cell["p50"] <= cell["p99"] <= cell["max"] < math.inf
            total += cell["checked"]
print(total, "verified timed reads")
for control in (True, False):
    trials = [row for row in rows if (row["arms"][0] == row["arms"][1]) == control]
    for profile in profiles:
        for metric in ("p50", "p99"):
            a, b = zip(*[[cell[metric] for cell in row["profiles"][profile]] for row in trials])
            changes = [(y/x - 1) * 100 for x, y in zip(a, b)]
            split = [median(d for d, r in zip(changes, trials) if r["first"] == j) for j in (0, 1)]
            print("control" if control else "candidate", profile, metric,
                  f"{median(a):.2f} → {median(b):.2f}, {median(changes):+.2f}%",
                  f"lower {sum(d < 0 for d in changes)}/16",
                  f"first arm 0/1: {split[0]:+.2f}% / {split[1]:+.2f}%")
