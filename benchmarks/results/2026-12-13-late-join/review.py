"""Recheck the arrival model, paired trial order and quantiles offline."""
import gzip
import json
from pathlib import Path
from statistics import median


def stats(trial, lag, early):
    if trial["lag_us"] != lag or trial["early"] is not early or len(trial["samples"]) != 512:
        raise ValueError("unexpected trial")
    checks, firsts, lasts, joins = [], [], [], []
    for row in trial["samples"]:
        check, first, last, joined = row
        if (not all(type(n) is int for n in row) or not 0 < check < first <= last
                or joined != int(bool(lag and early and check >= lag * 1000))
                or (first == last) != (not lag or bool(joined)) or last < lag * 1000):
            raise ValueError("inconsistent timing or join")
        checks.append(check)
        firsts.append(first)
        lasts.append(last)
        joins.append(joined)
    return [100 * sum(joins) / len(joins), median(checks) / 1000,
            median(firsts) / 1000, sorted(firsts)[506] / 1000,
            median(lasts) / 1000, sorted(lasts)[506] / 1000,
            sum(lasts) / len(lasts) / 1000]


def review(rows):
    results = {lag: [] for lag in (0, 100, 150, 200)}
    if len(rows) != 48:
        raise ValueError("incomplete run")
    it = iter(rows)
    for cycle in range(3):
        for lag in (results if cycle != 1 else reversed(results)):
            a, b, c, d = [stats(next(it), lag, flag) for flag in (False, True, True, False)]
            results[lag].extend([(a, b), (d, c)])
    print("| Lag µs | Arm | Joined % | Check p50 | First p50 | First p99 | End p50 | End p99 | End mean | Faster mean pairs |")
    print("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for lag, pairs in results.items():
        for i, arm in enumerate(("control", "early")):
            metrics = [median(col) for col in zip(*(pair[i] for pair in pairs))]
            wins = sum(pair[i][-1] < pair[1-i][-1] for pair in pairs)
            print("|", lag or "solo", "|", arm, "|", " | ".join(f"{v:.1f}" for v in metrics), "|", wins, "|")


if __name__ == "__main__":
    with gzip.open(Path(__file__).with_name("trials.jsonl.gz"), "rt") as stream:
        review([json.loads(line) for line in stream])
