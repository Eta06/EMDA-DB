"""Verify the complete run before comparing resource policies."""
import argparse
from bisect import bisect_right
import gzip
import json
from pathlib import Path
import re
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "2026-12-13-tls-point-concurrency"))
from analyze import check, require, workload

ORDER = "ABDCBCADCDBADACB"
MIB = 1 << 20


def trace(row, phase):
    arm = row["arm"]
    period = 10000 if arm == "E" else 100000
    expected = dict(period=period, quota=period * (2 if arm in "AB" else 1),
                    high=str(60 * MIB) if arm in "BCE" else "max")
    require(row[phase]["limits"] == expected, "unexpected resource policy")
    samples = row[phase]["samples"]
    require(len(samples) >= 2 and all(len(s) == 9 and type(s[0]) is int and
            all(type(n) is int and n >= 0 for n in s[1:]) for s in samples), "bad samples")
    require(all(a[0] < b[0] and all(a[i] <= b[i] for i in range(4, 9))
                for a, b in zip(samples, samples[1:])), "counter or time regression")
    if arm in "AD":
        require(samples[-1][4] == 0, "unexpected memory.high event")
    if phase == "restart":
        return
    require(samples[0][0] < 0 and samples[-1][0] >= row["elapsed_ns"], "partial trace")
    timed = [s for s in samples if 0 <= s[0] <= row["elapsed_ns"]]
    require(len(timed) > 1, "missing timed samples")
    metrics = {k: max(s[i] for s in timed) / MIB
               for i, k in enumerate(("anon_mib", "file_mib", "kernel_mib"), 1)}
    for i, k in enumerate(("high", "max", "throttles", "throttled_us", "cpu_us"), 4):
        metrics[k] = timed[-1][i] - timed[0][i]
    metrics["load_peak_mib"] = row["load"]["memory.peak"] / MIB
    metrics["restart_peak_mib"] = row["restart"]["memory.peak"] / MIB
    # A positive delta timestamps accounting, not the exact stall interval.
    ends = [b[0] for a, b in zip(samples, samples[1:]) if b[7] > a[7]]
    begins = [a[0] for a, b in zip(samples, samples[1:]) if b[7] > a[7]]
    calls = [(t, dt) for ts, ds in zip(row["starts"][1:], row["lanes"][1:])
             for t, dt in zip(ts, ds)]
    for name, threshold in (("all", 0), ("slow", 5000000)):
        selected = [(t, dt) for t, dt in calls if dt > threshold]
        metrics[name + "_gets"] = len(selected)
        metrics[name + "_touching"] = sum(
            (idx := bisect_right(ends, t)) < len(ends) and begins[idx] < t + dt
            for t, dt in selected)
    return metrics


def summarize(path, digest, report, period):
    order = "CEECECCE" if period else ORDER
    arms = "CE" if period else "ABCD"
    pairs = ["EC"] if period else ["BA", "CD", "DA", "CB"]
    require(re.fullmatch("[a-f0-9]{64}", digest), "binary digest")
    with (gzip.open if path.endswith(".gz") else open)(path, "rt") as f:
        rows = [json.loads(line) for line in f]
    require(len(rows) == len(order), "incomplete trial set")
    hashes = [workload(lane) for lane in range(5)]
    series = {arm: [] for arm in arms}
    for i, row in enumerate(rows):
        m = check(row, 4, 64, i, dict.fromkeys(series, digest), hashes,
                  order=order, report_overages=report)
        m.update(trace(row, "load"))
        trace(row, "restart")
        series[row["arm"]].append(m)
    for arm, trials in series.items():
        print(arm, "total GETs / touching throttle windows, all then >5ms",
              *(sum(t[key] for t in trials) for key in
                ("all_gets", "all_touching", "slow_gets", "slow_touching")))
    print("metric", *series, "paired lower counts", *(a+"<"+b for a, b in pairs))
    for key in m:
        values = {arm: [item[key] for item in trials] for arm, trials in series.items()}
        print(key, *(round(median(v), 4) for v in values.values()),
              *(sum(x < y for x, y in zip(values[a], values[b])) for a, b in pairs))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path")
    parser.add_argument("sha256")
    parser.add_argument("--report-overages", action="store_true")
    parser.add_argument("--period", action="store_true")
    args = parser.parse_args()
    summarize(args.path, args.sha256, args.report_overages, args.period)
