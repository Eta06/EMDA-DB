from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import tarfile

RESULTS = Path(__file__).resolve().parent.parent
INPUTS = [
    ("2026-11-30-kv-pi-inline-queue-matched", "candidate", 5),
    ("2026-11-30-kv-protected-group-reuse", "reuse", 7),
]

reports = []
for name, emda_mode, rounds in INPUTS:
    archive_path = RESULTS / name / "raw-results.tar.gz"
    with tarfile.open(archive_path) as archive:
        matrix_file = archive.extractfile("matrix.json")
        assert matrix_file is not None
        raw = matrix_file.read()
    matrix = json.loads(raw)
    cells = []
    for clients in (3, 16):
        for variant in (emda_mode, "sqlite"):
            runs = []
            matching = [case for case in matrix["cases"]
                        if case["clients"] == clients and case["variant"] == variant]
            assert [case["round"] for case in matching] == list(range(1, rounds + 1))
            for case in matching:
                result = case["result"]
                assert result["engine"] == ("sqlite" if variant == "sqlite" else "emda")
                assert result["verified_after_reopen"] == clients * 1000
                assert len(result["samples_ns"]) == clients
                assert all(len(client) == 1000 and min(client) > 0 for client in result["samples_ns"])
                samples = sorted(sample for client in result["samples_ns"] for sample in client)
                top_count = len(samples) // 100
                top_total = sum(samples[-top_count:])
                total = sum(samples)
                runs.append(dict(round=case["round"], top_count=top_count,
                                 top_write_time_ns=top_total, total_write_time_ns=total,
                                 top_time_percent=100 * top_total / total,
                                 longest_write_ns=samples[-1], wall_ns=result["wall_ns"]))
            fields = ("top_time_percent", "longest_write_ns", "wall_ns")
            cells.append(dict(clients=clients, variant=variant,
                              medians={field: median(run[field] for run in runs) for field in fields},
                              runs=runs))
    reports.append(dict(archive=name, matrix_sha256=sha256(raw).hexdigest(), cells=cells))

print(json.dumps(reports, indent=2))
