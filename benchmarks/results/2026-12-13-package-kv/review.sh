set -eu
# From repository root, pass a copy of this run's results directory.
out=$1
(cd "$out"; sha256sum -c SHA256SUMS)
for n in 1 4; do
  python3 -m scripts.benchmarks.kv_competitors.report "$out/c$n" --include-driver | diff -u "$out/c$n/table.md" -
  python3 -m scripts.benchmarks.kv_competitors.report "$out/c$n" --include-driver --operations > "$out/c$n/details.md"
done
python3 benchmarks/results/2026-12-13-service-startup/startup_summary.py "$out/c1" > "$out/startup.md"
python3 - "$out" <<'PY'
import json
from pathlib import Path
import sys

for n in (1, 4):
    root = Path(sys.argv[1]) / f"c{n}"
    ref = Path("benchmarks/results/2026-12-13-equal-budget-kv") / f"c{n}"
    for profile in ("ordinary", "economy"):
        name = f"{profile}.json"
        data = json.loads((root / name).read_text())
        prior = json.loads((ref / name).read_text())
        if (data["sha256"] != "f336bf6593a4bda507bb3be878e157b8609203c5a16f49d50fb1a8d61b1b5c9a"
                or data["budget"] != "equal-total" or data["clients"] != n
                or len(data["benchmark"]["rounds"]) != 3
                or data["benchmark"]["workload"] != prior["benchmark"]["workload"]):
            raise ValueError(name)
PY
