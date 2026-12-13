from itertools import product
import json
from pathlib import Path
from statistics import median

data = json.loads(Path("results.json").read_text())
trials = data["results"]
if len(trials) != 64 or data["A"] == data["B"]:
    raise ValueError("invalid experiment")
for size, profile in product([64, 4096], ["ordinary", "economy"]):
    cell = [t for t in trials if t["profile"] == profile and t["bytes_per_value"] == size]
    for i in range(8):
        pair = [r for r in cell if r["pair"] == i]
        if "".join(r["arm"] for r in pair) != ("AB" if i % 4 in (0, 3) else "BA"):
            raise ValueError("missing or misordered pair")
        if pair[0]["frame"] != pair[1]["frame"]:
            raise ValueError("frame mismatch")
        if any((r["verified"], r["requests"], r["width"]) != (2048, 128, 16) for r in pair):
            raise ValueError("incomplete trial")
    print(size, profile)
    for field in ["encoding_us", "driver_ms", "keys_s", "request_p50_us", "request_max_us"]:
        a, b = [[r[field] for r in cell if r["arm"] == arm] for arm in "AB"]
        wins = sum(y > x if field == "keys_s" else y < x for x, y in zip(a, b))
        print(f"  {field} {median(a):.2f} {median(b):.2f} {100*(median(b)/median(a)-1):+.1f}% {wins}/8")
