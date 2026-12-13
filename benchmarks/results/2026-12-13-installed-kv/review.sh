set -eu
out=$1
for path in "$out" "$out/fresh"; do
  (cd "$path"; if command -v sha256sum >/dev/null; then sha256sum -c SHA256SUMS; else shasum -a 256 -c SHA256SUMS; fi)
done
for cell in c1 c4 large1 large4 fresh; do
  python3 -B -m scripts.benchmarks.kv_competitors.report "$out/$cell" --include-driver | diff -u "$out/$cell/table.md" -
  python3 -B -m scripts.benchmarks.kv_competitors.report "$out/$cell" --include-driver --operations > "$out/$cell/details.md"
done
python3 -B benchmarks/results/2026-12-13-service-startup/startup_summary.py "$out/fresh" > "$out/startup.md"
python3 -B - "$out" <<'PY'
import json
from pathlib import Path
import sys
from scripts.benchmarks.kv_competitors.workload import WorkloadSpec, generate_workload

total = 0
for cell in ("c1", "c4", "large1", "large4", "fresh"):
    n = 4 if cell.endswith("4") else 1
    size = 4096 if cell.startswith("large") else 64
    plan = generate_workload(WorkloadSpec(clients=n, ops_per_client=1000,
                             preload_keys_per_client=256, value_bytes=size))
    for name in ("ordinary", "economy", "postgres", "redis", "mongodb", "sqlite"):
        path = Path(sys.argv[1]) / cell / f"{name}.json"
        data = json.loads(path.read_text())
        bench = data["benchmark"]
        if (data["budget"] != "equal-total" or len(bench["rounds"]) != 3
                or bench["workload"]["digest_sha256"] != plan.digest_sha256
                or bench["workload"]["timed_total_ops"] != n * 1000):
            raise ValueError(path)
        if name in ("ordinary", "economy") and data["sha256"] != "fa9b728bb9b28f228c15f32c3913d9132743b86c696f7c0e4b5b0118819f6498":
            raise ValueError(path)
        if cell == "fresh" and name != "sqlite":
            startup = data["startup_idle"]
            if startup["initial_storage"] != "fresh" or len(startup["samples"]) != 3:
                raise ValueError(path)
        total += 3 * n * 1000
print(total, "timed operations")
PY
