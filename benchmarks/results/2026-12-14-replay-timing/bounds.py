"""Upper bounds on batch submissions before each long call finishes."""
from bisect import bisect_right
import gzip
from itertools import accumulate
import json
from pathlib import Path


def upper_bounds(lanes, wall):
    # Each lane is sequential and lies inside the common wall interval.
    # Put all slack before the target and after all other lanes.
    times = [list(accumulate(lane, initial=0)) for lane in lanes]
    if any(t[-1] > wall for t in times) or any(d <= 0 for lane in lanes for d in lane):
        raise ValueError("bad durations")
    for t in times:
        for end in t[1:]:
            latest = wall - (t[-1] - end)
            # Include ties and even an immediate next submission on this lane.
            yield sum(min(len(other) - 1, bisect_right(other, latest)) for other in times)


def shared_wait(lanes, wall):
    # Latest possible start through earliest possible finish. A common
    # interval is inside an outstanding call on every lane in every schedule.
    edges = []
    for lane in lanes:
        slack = wall - sum(lane)
        for d, end in zip(lane, accumulate(lane)):
            if d > slack:
                edges.extend([(end - d + slack, 1), (end, -1)])
    current = longest = previous = 0
    for time, delta in sorted(edges):
        if current == len(lanes):
            longest = max(longest, time - previous)
        previous = time
        current += delta
    return longest


def summarize():
    for workload in ("wide", "hot"):
        path = Path(__file__).resolve().parent.parent / "2026-12-14-integrated-replay" / (workload + ".jsonl.gz")
        with gzip.open(path, "rt") as stream:
            next(stream)
            rows = list(map(json.loads, stream))
        for arm in "AC":
            slow = []
            for r in rows:
                if r["arm"] != arm:
                    continue
                durations = r["commit_ns"]
                lanes = [durations[i:i + 800] for i in range(0, 3200, 800)]
                if max(durations) > 300_000_000:
                    print(arm, r["pair"], "common outstanding ns", shared_wait(lanes, r["wall_ns"]))
                for d, bound in zip(durations, upper_bounds(lanes, r["wall_ns"]), strict=True):
                    if d > 50_000_000:
                        slow.append((d, bound, r["pair"]))
            first = 890 if arm == "C" else 1017
            print(workload, arm, "slow", len(slow), "definitely before threshold",
                  sum(b < first for _, b, _ in slow), "worst (ns, bound, pair)", max(slow))


if __name__ == "__main__":
    summarize()
