from itertools import product
import json
from pathlib import Path
from statistics import median

data = json.loads(Path("results.json").read_text())
reverse = json.loads(Path("reverse.json").read_text())
for key in ("servers", "sdk_sha256", "python", "tls"):
    if data[key] != reverse[key]:
        raise ValueError("mismatched builds")
trials = data["results"] + [dict(row, pair=8+row["pair"]) for row in reverse["results"]]
if len(trials) != 128 or data["servers"]["A"] == data["servers"]["B"]:
    raise ValueError("invalid experiment")
for size, profile in product([64, 4096], ["ordinary", "economy"]):
    cell = [t for t in trials if t["profile"] == profile and t["bytes_per_value"] == size]
    for i in range(16):
        pair = [r for r in cell if r["pair"] == i]
        if "".join(r["arm"] for r in pair) != ("AB" if (i % 4 in (0, 3)) != (i >= 8) else "BA"):
            raise ValueError("missing or misordered pair")
        for row in pair:
            if not (0 < row["cpu_ns"] and
                    0 < row["request_p50_us"] <= row["request_p99_us"] <= row["request_max_us"]
                    and round(2048e9 / row["wall_ns"], 1) == row["keys_s"]):
                raise ValueError("bad samples")
            row["cpu_us_per_commit"] = row["cpu_ns"] / 128000
        if any((r["verified"], r["requests"], r["width"]) != (2048, 128, 16) for r in pair):
            raise ValueError("incomplete trial")
    print(size, profile)
    for field in ["cpu_us_per_commit", "keys_s", "request_p50_us", "request_p99_us"]:
        a, b = [[r[field] for r in cell if r["arm"] == arm] for arm in "AB"]
        wins = sum(y > x if field == "keys_s" else y < x for x, y in zip(a, b))
        print(f"  {field} {median(a):.2f} {median(b):.2f} {100*(median(b)/median(a)-1):+.1f}% {wins}/16")

tail = json.loads(Path("tail.json").read_text())
if any(data[k] != tail[k] for k in ("servers", "sdk_sha256", "python", "tls")):
    raise ValueError("mismatched tail builds")
cell = tail["results"]
if len(cell) != 24:
    raise ValueError("incomplete tail run")
for i, row in enumerate(cell):
    if row["pair"] != i//2 or row["arm"] != "ABBABAAB"[i%8]:
        raise ValueError("unexpected tail pair")
    if (row["profile"], row["bytes_per_value"], row["width"], row["requests"], row["verified"]) != (
            "ordinary", 4096, 16, 512, 8192):
        raise ValueError("incomplete tail trial")
    row["cpu_us_per_commit"] = row["cpu_ns"] / 512000
print("ordinary 4096, 512 requests")
for field in ["cpu_us_per_commit", "keys_s", "request_p50_us", "request_p99_us"]:
    a, b = [[r[field] for r in cell if r["arm"] == arm] for arm in "AB"]
    wins = sum(y > x if field == "keys_s" else y < x for x, y in zip(a, b))
    print(f"  {field} {median(a):.2f} {median(b):.2f} {100*(median(b)/median(a)-1):+.1f}% {wins}/12")
