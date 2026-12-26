"""Validate the archived trials, then print per-workload medians and paired wins."""
import json
import math
from pathlib import Path
import re
from statistics import median
import sys

ORDER = ("base", "candidate", "candidate", "base") * 6
MIB = 1 << 20
EVENTS = {"oom": 0, "oom_kill": 0, "oom_group_kill": 0}


def check(ok, label):
    if not ok:
        raise ValueError(label)


def trials(root, platform, kind, groups, hashes):
    path = root / f"{platform}-{kind}.jsonl"
    lines = path.read_text().splitlines()
    size = len(ORDER)
    check(len(lines) == size * len(groups), path)
    for g, group in enumerate(groups):
        batch = []
        for i, arm in enumerate(ORDER):
            row = json.loads(lines[g * size + i])
            label = f"{path.name} {group} trial {i}"
            check(row["trial"] == i and row["build"] == arm, label)
            check(all(0 < row[k] < math.inf for k in ("process_wall_ms", "process_cpu_ms")), label)
            artifact = "hot_readers" if kind.startswith("hot") else "bench"
            check(row["binary_sha256"] == hashes[f"{platform}/{arm}/{artifact}"], label)
            if kind.startswith("hot"):
                check(row["rlib_sha256"] == hashes[f"{platform}/{arm}/rlib"], label)
            batch.append(row)
        yield group, batch


def summary(name, batch, *, require_gain=False):
    # Reverse each BA pair before counting which build won.
    check(len(batch) == len(ORDER), f"{name} needs 12 pairs")
    pairs = [batch[i:i + 2][::1 if i % 4 == 0 else -1] for i in range(0, len(batch), 2)]
    check(len({(r["hits"], r["misses"], r["cache_bytes"]) for r in batch}) == 1, name)
    for r in batch:
        check(0 < r["reads_s"] < math.inf and 0 <= r["p50_us"] <= r["p99_us"] < math.inf, name)
    a, b = (median(r["reads_s"] for r in side) for side in zip(*pairs))
    p, q = (median(r["p99_us"] for r in side) for side in zip(*pairs))
    wins = sum(b["reads_s"] > a["reads_s"] for a, b in pairs)
    losses = sum(b["reads_s"] < a["reads_s"] for a, b in pairs)
    slower = sum(b["p99_us"] > a["p99_us"] for a, b in pairs)
    # Check both paired drops and a shift in the medians with consistent direction.
    rate_drops = sum(y["reads_s"] < 0.97 * x["reads_s"] for x, y in pairs)
    tail_rises = sum(y["p99_us"] > 1.10 * x["p99_us"] for x, y in pairs)
    flag = (rate_drops >= 9 or tail_rises >= 9
            or (b < 0.97 * a and losses >= 9) or (q > 1.10 * p and slower >= 9))
    print(f"{name:23} {a:10.0f} {b:10.0f} {100*(b/a-1):+6.1f}% {wins:2} "
          f"{p:9.3f} {q:9.3f} {slower:2}{' review' if flag else ''}")
    check(not flag, f"{name} needs a regression review and a confirmation run")
    if require_gain:
        check(b > a, f"{name} did not improve hot throughput")
    return sum(r["reads"] for r in batch)


def process_cost(name, batch):
    base, candidate = (median(row["process_cpu_ms"] for row in batch if row["build"] == arm)
                       for arm in ("base", "candidate"))
    print(f"  {name} process CPU ms {base:.2f} -> {candidate:.2f} "
          f"({100 * (candidate / base - 1):+.1f}%)")


def cache(root, platform, cold, hashes):
    keys = 1_000_000 if cold else 500_000
    kind = "64m" if cold else "cache"
    total = 0
    for mb, batch in trials(root, platform, kind, [8] if cold else [8, 0, 32], hashes):
        name = f"{platform} {kind} {mb}M"
        for r in batch:
            check(r["capacity"] == mb * MIB, name)
            if cold:
                check(r["memory_max"] == 64 * MIB and r["swap_max"] == 0
                      and r["peak_bytes"] > 0 and r["resident_before"] == [0, 0]
                      and r["events"] == EVENTS, name)
            check(len(r["rows"]) == 3, name)
        for i, phase in enumerate(("warmup", "wide", "hot")):
            rows = [r["rows"][i] for r in batch]
            for row in rows:
                check(row["phase"] == phase and row["keys"] == keys and row["reads"] == 20_000
                      and row["active_keys"] == (64 if phase == "hot" else keys)
                      and row["limit_bytes"] == mb * MIB and 0 <= row["cache_bytes"] <= mb * MIB
                      and min(row["hits"], row["misses"]) >= 0
                      and row["hits"] + row["misses"] == (20_000 if mb else 0), name)
            total += summary(f"{name} {phase}", rows,
                             require_gain=not cold and mb == 8 and phase == "hot")
        process_cost(name, batch)
    return total


def hot(root, platform, hashes, kind="hot"):
    groups = [(n, width) for n in (1, 4) for width in (1, 64, 192)]
    total = 0
    for (n, width), batch in trials(root, platform, kind, groups, hashes):
        name = f"{platform} {n}x{width}"
        for r in batch:
            check(r["readers"] == n and r["hot_keys"] == r["cached_blocks"] == width
                  and r["reads_per_reader"] == 200_000 and r["reads"] == r["hits"] == 200_000 * n
                  and r["misses"] == 0 and r["block_bytes"] == 32768
                  and 0 < r["cache_bytes"] <= r["cache_limit_bytes"] == 8 * MIB
                  and r["sample_stride"] == 127
                  and r["samples"] == sum(len(range(t * 31, 200_000, 127)) for t in range(n))
                  and r["elapsed_s"] > 0 and abs(r["reads"] / r["elapsed_s"] - r["reads_s"]) < 1, name)
        total += summary(name, batch, require_gain=n == 1 and width > 1)
        process_cost(name, batch)
    return total


def allocations(root, platform):
    rows = {}
    for line in (root / f"{platform}-allocation.txt").read_text().splitlines():
        arm, *values = line.split()
        r = {k: int(v) for k, v in (value.split("=") for value in values)}
        key = arm, r["keys"]
        check(key not in rows and r["reads"] == 120_000 and r["alloc_calls"] >= r["reads"]
              and r["open_bytes"] > 0 and r["requested_bytes"] >= 64 * r["reads"]
              and r["over_payload_bytes"] == r["retained_bytes"] - r["payload_bytes"] >= 0, key)
        rows[key] = r
    check(len(rows) == 6, "allocation rows")
    for width in (1, 64, 192):
        a, b = (rows[arm, width] for arm in ("base", "candidate"))
        check(a["payload_bytes"] == b["payload_bytes"] > 0, width)
        delta = [a[k] - b[k] for k in ("alloc_calls", "requested_bytes", "over_payload_bytes")]
        check(min(delta) > 0 if width > 1 else min(delta) >= 0, width)
        open_cost = b["open_bytes"] - a["open_bytes"]
        net = delta[2] - open_cost
        if width > 1:
            check(net > 0, f"{platform} {width} net live bytes")
        print(f"{platform} {width} keys: saved {delta[0]} calls and {delta[1]} requested B, "
              f"open cost {open_cost:+} B, net live saving {net} B")


def read_hashes(root):
    hashes = {}
    for line in (root / "binaries.sha256").read_text().splitlines():
        sha, name = line.split()
        check(name not in hashes and re.fullmatch(r"[0-9a-f]{64}", sha), name)
        hashes[name] = sha
    expected = {f"{os}/{arm}/{kind}" for os in ("linux", "mac")
                for arm in ("base", "candidate") for kind in ("bench", "hot_readers", "allocation", "rlib")}
    check(set(hashes) == expected and len(set(hashes.values())) == 16, "distinct binary hashes")
    return hashes


def main(root):
    hashes = read_hashes(root)
    print("workload                  base GET/s candidate   delta  W  p99 base candidate  L")
    total = 0
    for platform in ("linux", "mac"):
        total += cache(root, platform, False, hashes)
        total += hot(root, platform, hashes)
        if platform == "linux":
            total += cache(root, platform, True, hashes)
        allocations(root, platform)
    print(f"{total:,} timed GETs. W = throughput wins, L = p99 losses in 12 pairs. p99 in µs.")
    print("Independent macOS reader confirmation, excluded from the primary medians")
    confirmation = hot(root, "mac", hashes, kind="hot-confirm")
    print(f"{confirmation:,} additional timed GETs.")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent)
