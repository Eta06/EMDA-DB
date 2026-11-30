"""Measure next-group readiness in the archived synchronous-client traces."""
from collections import defaultdict
from hashlib import sha256
import json
from math import ceil
import sys

raw = sys.stdin.buffer.read()
matrix = json.loads(raw)
assert matrix["cpu_affinity"] == [0, 1] and matrix["architecture"] == "aarch64"
assert len(matrix["cases"]) == 40

def percentiles(values):
    values = sorted(values)
    return [values[ceil(p * len(values)) - 1] / 1000 for p in (.5, .95, .99)]

stats = {}
for clients in (3, 16):
    rounds = []
    effects = defaultdict(list)
    for case in matrix["cases"]:
        if case["clients"] != clients or case["variant"] != "probe-on":
            continue
        result = case["result"]
        assert result["verified_after_reopen"] == 1000 * clients
        writes = [duration for worker in result["samples_ns"] for duration in worker]
        assert len(writes) == clients * 1000
        bounds = {int(key): value for key, value in case["bounds"].items()}
        assert sorted(bounds) == list(range(len(writes)))
        groups = defaultdict(list)
        records = case["phase_samples"]
        assert sorted(row[0] for row in records) == list(range(len(writes)))
        for key, queue, collection, append, sync, publish, size, admitted, wake in records:
            begin, end = bounds[key]
            assert begin <= admitted <= admitted + queue <= wake <= end
            assert end - begin == writes[key]
            assert wake == admitted + queue + append + sync + publish
            assert 1 <= size <= clients
            groups[wake].append((key, begin, admitted, admitted + queue, append, sync, publish, size))
        previous_end = None
        checked_requests = 0
        counts = defaultdict(int)
        for wake, group in sorted(groups.items()):
            starts = {(row[3], *row[4:]) for row in group}
            assert len(starts) == 1
            (start, append, sync, publish, size), = starts
            assert len(group) == size and wake == start + append + sync + publish
            snapshot = start + append + sync
            if previous_end is not None:
                assert previous_end <= start
                counts["groups"] += 1
                for timing, index in (("begun", 1), ("admitted", 2)):
                    timestamps = [row[index] for row in group]
                    ready = sum(stamp < previous_end for stamp in timestamps)
                    counts[f"any_{timing}_before_previous_sync_end"] += ready > 0
                    counts[f"all_{timing}_before_previous_sync_end"] += ready == size
                    counts[f"requests_{timing}_before_previous_sync_end"] += ready
                    effects[f"earliest_{timing}_relative_to_previous_sync_end_us"].append(min(timestamps) - previous_end)
                    effects[f"latest_{timing}_relative_to_previous_sync_end_us"].append(max(timestamps) - previous_end)
                checked_requests += size
            previous_end = snapshot
        counts["requests_excluding_first_group"] = checked_requests
        counts["traced_requests_including_first_group"] = len(records)
        rounds.append(dict(round=case["round"], **counts))
    assert sorted(row["round"] for row in rounds) == list(range(1, 6))
    totals = {k: sum(row[k] for row in rounds) for k in rounds[0] if k != "round"}
    assert totals["traced_requests_including_first_group"] == clients * 5000
    stats[str(clients)] = dict(totals=totals, per_round=rounds,
                               p50_p95_p99={k: percentiles(v) for k, v in effects.items()})
print(json.dumps(dict(raw_sha256=sha256(raw).hexdigest(), cells=stats), indent=2))
