"""Check all runs before showing median per-process timings and paired direction."""
import argparse
import gzip
import hashlib
import json
import math
from pathlib import Path
import random
import re
from statistics import median

CELLS = ((4, 64), (4, 256), (1, 64), (1, 256))
ORDER = "ABBA" * 2


def require(ok, message):
    if not ok:
        raise ValueError(message)


def workload(lane):
    digest = hashlib.sha256()
    rng = random.Random(0x5EED0003 + lane)
    for i in range(3000 if lane else 600):
        if lane:
            n = rng.randrange(1_000_000)
            digest.update(("%015d" % n).encode())
            digest.update(n.to_bytes(8, "big"))
            digest.update(bytes([n % 251]) * 56)
        else:
            digest.update(("receipt/%06d" % i).encode())
            digest.update(hashlib.sha512(i.to_bytes(8, "big")).digest())
    return digest.hexdigest()


def check(row, readers, limit, i, binaries, workloads, *, order=ORDER, report_overages=False):
    arm = order[i]
    require((row["trial"], row["arm"], row["limit"], row["readers"]) == (i, arm, limit, readers),
            "unexpected trial order")
    require(row["binary"] == binaries[arm], "wrong binary")
    require(row["workloads"] == workloads[:readers + 1], "changed requests")
    require(row["reopened"] == 600, "missing acknowledgements on reopen")
    require(row["before"]["records.log"]["bytes"] == 101000028
            and row["before"]["base.emda-cp"]["bytes"] == 34000100
            and all(v["resident"] == 0 for v in row["before"].values()), "fixture mismatch")
    for phase in ("load", "restart"):
        counters = row[phase]
        require(counters["memory.max"] == limit * 2**20 and counters["memory.swap.max"] == 0
                and type(counters["memory.peak"]) is int and counters["memory.peak"] > 0
                and counters["oom"] == counters["oom_kill"] == 0, "invalid memory evidence")
        over = counters["memory.peak"] - counters["memory.max"]
        if over > 0:
            warning = f"{readers} readers {limit} MiB trial {i} {arm} {phase}: peak exceeded limit by {over} bytes"
            require(report_overages, warning)
            print("MEMORY CHECK FAILED:", warning)
        stats = counters["economy"]
        writes = 600 if phase == "load" else 0
        require(stats["group_commit"] is True and stats["grouped_records"] == writes
                and stats["group_syncs"] == writes and not any(stats[k] for k in
                    ("refused", "failed_groups", "worker_errors", "queue_rejections",
                     "capacity_rejections", "single_commits")), "wrong commit counters")
    lanes = row["lanes"]
    elapsed = row["elapsed_ns"]
    require(type(elapsed) is int and elapsed > 0, "elapsed")
    require(list(map(len, lanes)) == [600] + [3000] * readers, "missing calls")
    require(all(all(type(t) is int and t > 0 for t in lane) and sum(lane) <= elapsed
                for lane in lanes), "invalid latency samples")
    starts = row["starts"]
    require(list(map(len, starts)) == list(map(len, lanes)), "missing start times")
    for ts, durations in zip(starts, lanes):
        require(all(type(t) is int and 0 <= t and t + duration <= stop
                    for t, duration, stop in zip(ts, durations, ts[1:] + [elapsed])),
                "invalid intervals")
    overlaps = 0
    for i, (t, duration) in enumerate(zip(starts[0], lanes[0])):
        first = min([t] + [ts[5*i] for ts in starts[1:]])
        if i:
            require(first >= last, "round barrier")
        last = max([t + duration] + [ts[5*i+4] + ds[5*i+4]
                                    for ts, ds in zip(starts[1:], lanes[1:])])
        overlaps += any(ts[j] < t + duration and t < ts[j] + ds[j]
                        for ts, ds in zip(starts[1:], lanes[1:]) for j in range(5*i, 5*i+5))
    require(overlaps > 0, "no overlapping client calls")
    metrics = {"wall_s": elapsed / 1e9, "overlap_pct": 100 * overlaps / 600}
    for name, samples in (("put", lanes[0]), ("get", sum(lanes[1:], []))):
        times = sorted(samples)
        for percentile in (50, 99, 100):
            metrics[f"{name}_p{percentile}_us"] = times[math.ceil(len(times)*percentile/100)-1] / 1000
    metrics["cpu_s"] = row["load"]["cpu_us"] / 1e6
    metrics["reads_mib"] = row["load"]["read_bytes"] / 2**20
    metrics["rss_mib"] = row["load"]["VmHWM"] / 1024
    return metrics


def analyze(path, a, b, *, report_overages=False, repeat=False):
    cells = ((4, 256), (4, 64)) if repeat else CELLS
    order = "BAAB" * 2 if repeat else ORDER
    require(a != b and all(re.fullmatch("[0-9a-f]{64}", x) for x in (a, b)), "binary digests")
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt") as stream:
        rows = [json.loads(line) for line in stream]
    require(len(rows) == len(cells) * len(order), "incomplete trial set")
    hashes = [workload(lane) for lane in range(5)]
    series = {}
    for j, cell in enumerate(cells):
        series[cell] = [check(rows[j * len(order) + i], *cell, i, {"A": a, "B": b}, hashes,
                              order=order, report_overages=report_overages)
                        for i in range(len(order))]
    for (readers, limit), trials in series.items():
        print(f"{readers} readers, {limit} MiB: metric A B change_percent pairs_B_lower")
        for metric in trials[0]:
            old, new = ([t[metric] for t, arm in zip(trials, order) if arm == expected]
                        for expected in "AB")
            x, y = median(old), median(new)
            print(metric, round(x, 4), round(y, 4), round(100*(y/x-1), 2) if x else "-",
                  sum(r < l for l, r in zip(old, new)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path")
    parser.add_argument("a")
    parser.add_argument("b")
    parser.add_argument("--repeat", action="store_true", help="check the reverse-order four-reader trials")
    parser.add_argument("--report-overages", action="store_true",
                        help="print each peak overage and continue timing analysis without qualifying memory")
    analyze(**vars(parser.parse_args()))
