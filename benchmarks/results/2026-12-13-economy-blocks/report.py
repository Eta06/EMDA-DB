"""Validate complete rotations and calculate medians from raw process reports."""
import json
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent


def data(name):
    return [json.loads(line) for line in (ROOT / name).read_text().splitlines()]


def directory_checks():
    rows = data("checks.jsonl")
    if len(rows) != 24:
        raise ValueError("missing ABBA verification phases")
    for i in (0, 12):
        for j, phase in enumerate(("warmup", "wide", "hot")):
            sample = rows[i+j:i+12:3]
            if any(p["phase"] != phase or p["reads"] != 20000 or
                   p["hits"] + p["misses"] != 20000 for p in sample):
                raise ValueError("incomplete verification")
            for metric in ("hits", "misses", "cache_bytes", "active_keys", "keys"):
                if len({p[metric] for p in sample}) != 1:
                    raise ValueError(f"cache behaviour changed for {metric}")


def mac():
    for file in ("mac.jsonl", "mac-repeat.jsonl"):
        rows = data(file)
        orders = [(32, 16, 4, 8), (16, 8, 32, 4), (8, 4, 16, 32), (4, 32, 8, 16)]
        if [(r["round"], r["kib"]) for r in rows] != [
                (i, size) for i, order in enumerate(orders) for size in order]:
            raise ValueError("incomplete Mac rotation")
        for row in rows:
            if [p["phase"] for p in row["phases"]] != ["warmup", "wide", "hot"]:
                raise ValueError("incorrect phases")
            for p in row["phases"]:
                if (p["keys"] != 1000000 or p["reads"] != 20000 or
                        p["hits"] + p["misses"] != p["reads"] or p["limit_bytes"] != 8388608):
                    raise ValueError("invalid sample")
        print(file, "KiB, wide/s, wide p99 us, hot/s, CPU s, peak RSS MiB")
        for size in orders[0]:
            group = [r for r in rows if r["kib"] == size]
            print(size, round(median(r["phases"][1]["reads_s"] for r in group)),
                  round(median(r["phases"][1]["p99_us"] for r in group), 2),
                  round(median(r["phases"][2]["reads_s"] for r in group)),
                  round(median(r["cpu"] for r in group), 3),
                  round(median(r["rss"] for r in group) / 2**20, 2))


def linux():
    rows = data("linux.jsonl")
    if [(r["trial"], r["arm"]) for r in rows] != [
            (i, a) for i, seq in enumerate(("ABDC", "BCAD", "CDBA", "DACB")) for a in seq]:
        raise ValueError("incomplete Linux rotation")
    if len({r["sha256"] for r in rows}) != 1:
        raise ValueError("different binaries")
    for r in rows:
        if r["arm"] != "A":
            target = 32768 if r["arm"] == "B" else 4096
            cached = "1.0" if r["arm"] == "D" else "8.0"
            for index, phase in enumerate(r["passes"], 1):
                fields = dict(field.split("=") for field in phase["cache"].split())
                if (int(fields["effective_block_bytes"]) != target
                        or fields["cached_mib"] != cached
                        or int(fields["cache_hits"]) + int(fields["cache_misses"]) != index * 20000):
                    raise ValueError("wrong block, cache or lookup count")
        engine = "sqlite" if r["arm"] == "A" else "economy"
        if (r["engine"] != engine or r["keys"] != 1000000 or r["events"]["oom"]
                or r["events"]["oom_kill"] or not 0 < r["peak_bytes"] <= 64 * 2**20
                or [(p["pass"], p["verified"]) for p in r["passes"]] != [
                    ("first", 20000), ("repeat", 20000)]):
            raise ValueError("invalid Linux observation")
    print("arm, repeat/s, repeat p99 us, repeat RSS MiB, open + 40k s, total read MiB")
    for arm in "ABCD":
        group = [r for r in rows if r["arm"] == arm]
        repeats = [r["passes"][1] for r in group]
        print(arm, round(median(p["ops_s"] for p in repeats)),
              round(median(p["p99_us"] for p in repeats), 1),
              round(median(p["memory"]["rss_kib"] for p in repeats) / 1024, 2),
              round(median(r["open_s"] + sum(p["elapsed_s"] for p in r["passes"])
                           for r in group), 3),
              round(median(r["open_read_bytes"] + sum(p["read_bytes"] for p in r["passes"])
                           for r in group) / 2**20, 1))


if __name__ == "__main__":
    directory_checks()
    mac()
    linux()
