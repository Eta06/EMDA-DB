"""Recompute elapsed-time and logical read counts from the paired runs."""
import gzip
import math
from pathlib import Path
from statistics import median

HERE = Path(__file__).parent
ORDER = ("base", "new", "new", "base")
CASES = {"tombstone_gaps": 192, "fully_live": 12192}
PAGES = (1024, 16)


def checked(condition):
    if not condition:
        raise ValueError("incomplete or inconsistent scan evidence")


def timings():
    samples = {(name, page): [] for name in CASES for page in PAGES}
    with gzip.open(HERE / "paired.log.gz", "rt") as stream:
        for cycle in range(1, 5):
            for arm in ORDER:
                def record(kind):
                    prefix, label, row, *fields = next(stream).split()
                    checked((prefix, label, row) == (str(cycle), arm, kind))
                    result = dict(field.split("=") for field in fields)
                    checked(result["case"] == name)
                    return result

                for name, live in CASES.items():
                    fixture = record("fixture")
                    checked(int(fixture["live"]) == live and int(fixture["tombstones"]) == 12192 - live)
                    checked(fixture["delta_runs"] == "1" and fixture["run_bytes"] == "321660")
                    for page in PAGES:
                        times = []
                        for rep in range(1, 17):
                            row = record("scan")
                            checked(int(row["rep"]) == rep and int(row["page"]) == page)
                            checked(int(row["scan_calls"]) == (live + page - 1) // page + 1)
                            checked(int(row["entries"]) == live and int(row["payload_bytes"]) == live * 24)
                            checked(row["verified"] == "true")
                            elapsed = float(row["elapsed_ms"])
                            checked(math.isfinite(elapsed) and elapsed > 0)
                            times.append(elapsed)
                        samples[name, page].append(median(times))
        checked(not stream.read())
    return samples


def counts(arm):
    results = {}
    with gzip.open(HERE / (arm + ".count.gz"), "rt") as stream:
        for name, live in CASES.items():
            for page in PAGES:
                for _ in range(2):
                    line = next(stream)
                    while line.startswith("block "):
                        line = next(stream)
                    checked(line.strip() == f"start {live} {page}")
                    count = 0
                    while (line := next(stream)).startswith("block "):
                        count += 1
                    checked(line.strip() == "end" and count > 0)
                    checked(results.setdefault((name, page), count) == count)
        checked("start " not in stream.read())
    return results


if __name__ == "__main__":
    old, new = counts("base"), counts("new")
    for key, values in timings().items():
        a, b = [[v for i, v in enumerate(values) if ORDER[i % 4] == arm]
                for arm in ("base", "new")]
        change = 100 * (median(b) / median(a) - 1)
        print(*key, median(a), median(b), f"{change:+.2f}%", old[key], new[key])
