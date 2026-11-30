from hashlib import sha256
import json
from math import ceil
from pathlib import Path
from statistics import median
import tarfile

RESULTS = Path(__file__).resolve().parent.parent
PHASE_ARCHIVE = "2026-11-30-kv-request-phase-trace"
SQLITE_ARCHIVES = (
    ("2026-11-30-kv-pi-inline-queue-matched", 5),
    ("2026-11-30-kv-protected-group-reuse", 7),
    ("2026-11-30-kv-collector-handoff-pi", 5),
)

def load_matrix(name):
    with tarfile.open(RESULTS / name / "raw-results.tar.gz") as archive:
        entry = archive.extractfile("matrix.json")
        assert entry is not None
        raw = entry.read()
    return json.loads(raw), sha256(raw).hexdigest()

def p50(values):
    ordered = sorted(values)
    return ordered[ceil(len(ordered) / 2) - 1]

def exact_writes(case):
    result = case["result"]
    clients = case["clients"]
    assert result["clients"] == clients and result["requests_per_client"] == 1000
    assert result["keys_per_request"] == 1 and result["verified_after_reopen"] == clients * 1000
    assert len(result["samples_ns"]) == clients
    assert all(len(client) == 1000 and min(client) > 0 for client in result["samples_ns"])
    return [ns for client in result["samples_ns"] for ns in client]

sqlite = {3: [], 16: []}
digests = {}
for name, rounds in SQLITE_ARCHIVES:
    matrix, digests[name] = load_matrix(name)
    for clients in sqlite:
        cases = [case for case in matrix["cases"]
                 if case["variant"] == "sqlite" and case["clients"] == clients]
        assert [case["round"] for case in cases] == list(range(1, rounds + 1))
        for case in cases:
            assert case["result"]["sqlite_version"] == "3.54.1"
            assert case["result"]["sqlite_busy_timeout_seconds"] == 15
            sqlite[clients].append(p50(exact_writes(case)))

phase, digests[PHASE_ARCHIVE] = load_matrix(PHASE_ARCHIVE)
assert phase["cpu_affinity"] == [0, 1] and phase["filesystem"] == "ext4"
summary = []
for clients, references in sqlite.items():
    target = median(references)
    cases = [case for case in phase["cases"]
             if case["clients"] == clients and case["variant"] == "probe-on"]
    assert [case["round"] for case in cases] == list(range(1, 6))
    rows = []
    for case in cases:
        writes = exact_writes(case)
        keys = set()
        for key, queue, _, append, sync, publish, _ in case["phase_samples"]:
            assert 0 <= key < len(writes) and key not in keys
            keys.add(key)
            outside = writes[key] - queue - append - sync - publish
            assert min(outside, queue, append, sync, publish) >= 0
            assert sync > 0
            rows.append((writes[key], queue, sync, outside, append, publish))
        assert len(keys) == len(writes)

    def median_with_sync_cut(cut):
        return p50(elapsed - min(cut, sync) for elapsed, _, sync, *_ in rows)

    # Preserve every non-sync phase from the trace and shorten each sync by
    # at most the same absolute amount. This is a sensitivity calculation.
    low, high = 0, max(row[2] for row in rows)
    assert median_with_sync_cut(high) < target
    while low < high:
        midpoint = (low + high) // 2
        if median_with_sync_cut(midpoint) < target:
            high = midpoint
        else:
            low = midpoint + 1
    assert median_with_sync_cut(low) < target
    assert low == 0 or median_with_sync_cut(low-1) >= target
    summary.append(dict(
        clients=clients, traced_requests=len(rows), sqlite_rounds=len(references),
        sqlite_p50_range_ns=[min(references), target, max(references)],
        actual_p50_ns=p50(value[0] for value in rows),
        without_queue_p50_ns=p50(elapsed-queue for elapsed,queue,*_ in rows),
        without_queue_and_outside_p50_ns=p50(elapsed-queue-outside for elapsed,queue,_,outside,*_ in rows),
        sync_alone_p50_ns=p50(value[2] for value in rows),
        sync_under_reference=sum(value[2] < target for value in rows),
        constant_sync_cut_for_reference_ns=low,
    ))
assert sum(row["traced_requests"] for row in summary) == 95_000
print(json.dumps(dict(raw_sha256=digests, summary=summary), indent=2))
