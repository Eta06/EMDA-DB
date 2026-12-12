"""Take medians after summing wall time and storage counters per process."""
import json
from pathlib import Path
from statistics import median

print("| Series | Arm | Open + 20k s | Open + 40k s | Open MiB | Total read MiB |")
print("|---|---|---:|---:|---:|---:|")
for series in (".", "zero", "packed"):
    path = Path(__file__).parent / series / "raw.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for arm in ("ABC" if series == "packed" else "ABCD"):
        subset = [r for r in rows if r["arm"] == arm]
        times = [median(r["open_s"] + sum(p["elapsed_s"] for p in r["passes"][:n])
                        for r in subset) for n in (1, 2)]
        disk = [median(r["open_read_bytes"] + sum(p["read_bytes"] for p in r["passes"][:n])
                       for r in subset) / 2**20 for n in (0, 2)]
        label = "initial" if series == "." else series
        print(f"| {label} | {arm} | {times[0]:.3f} | {times[1]:.3f} | {disk[0]:.3f} | {disk[1]:.1f} |")
