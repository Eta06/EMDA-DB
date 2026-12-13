"""Compare lookup misses including each lane's 48 warmups."""
import json
from pathlib import Path
from statistics import median

for name in ("fifo", "deferred", "adaptive"):
    data = json.loads(Path(__file__).with_name(name + ".json").read_text())
    trials = data["trials"]
    if ([t["arm"] for t in trials] != ["baseline", "candidate", "candidate", "baseline"] * 4
            or data["binaries"]["baseline"] == data["binaries"]["candidate"]):
        raise ValueError("incorrect comparison")
    n = data["requests"] + data["warmup"]
    print(name, data["binaries"])
    for profile in ("ordinary", "economy"):
        for case in ("two", "three", "mixed"):
            print(profile, case, end=" ")
            for arm in ("baseline", "candidate"):
                values = [t["profiles"][profile][case] for t in trials if t["arm"] == arm]
                if any(len(v) != 4 or min(v) < 0 or sum(v) != 4*n
                       or sum(v[2:]) != (3*n if case == "mixed" else 0) for v in values):
                    raise ValueError("missing requests")
                misses = [100*(v[1]+v[3])/(4*n) for v in values]
                print(f"{median(misses):.2f}% [{min(misses):.2f},{max(misses):.2f}]", end=" ")
            print()
