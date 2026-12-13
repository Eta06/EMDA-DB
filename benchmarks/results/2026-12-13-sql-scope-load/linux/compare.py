"""Revalidate recorded Linux results. Run from the checkout root."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
from statistics import median
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[3]))
from scripts.benchmarks import sql_scope_linux as bench
from scripts.benchmarks.economy_sql_linux import require


OLD = "ccae52031fb70182e438c1a7af9bd06812127f54403045faa833d9f18a9dd18d"
NEW = "f94be21fcf25841e9e319875a40a034c942dbcbf71556d57f8a87fab1273b2e7"
ARMS = ("baseline", "candidate")


def collect(root, filename, pinned, reverse, hashes):
    data = json.loads((root / filename).read_text())
    require(data["pinned"] is pinned and data["cycles"] == 4
            and data["requests"] == bench.REQUESTS and data["warmup"] == bench.load.WARMUP,
            "wrong settings")

    trials = data["trials"]
    require([t["arm"] for t in trials] == ["baseline", "candidate", "candidate", "baseline"] * 4,
            "wrong arm order")
    order = ARMS[::-1] if reverse else ARMS
    inputs = [data["inputs"][arm] for arm in order]
    require([item["sha256"] for item in inputs] == hashes, "wrong binary or order")
    values = defaultdict(list)
    counts = Counter()
    for trial in trials:
        limits = trial["limits"]
        quota, period = map(int, limits["cpu.max"].split())
        require(int(limits["memory.max"]) == 64 << 20 and limits["memory.swap.max"] == "0"
                and quota == 2 * period and period > 0, "unexpected cgroup")
        usage = {"memory.events": "\n".join(f"{k} {v}" for k, v in trial["events"].items()),
                 "memory.peak": str(trial["peak_bytes"]),
                 "cpu.stat": f"usage_usec {trial['cpu_after_us']}"}
        bench.validate(trial, trial["cpu_before_us"], usage)
        for profile, cases in trial["profiles"].items():
            for name, cell in cases.items():
                for lane in cell["lanes"]:
                    counts.update({k: lane[k] for k in ("visible", "hidden", "forbidden")})
                values[profile, name, order.index(trial["arm"])].append((
                    cell["reads_per_second"], cell["server_cpu_ns"] / (4 * bench.REQUESTS * 1000),
                    max(l["p99_us"] for l in cell["lanes"] if l["credential"] != "denied")))
    print(filename, counts, "max server bytes", max(t["peak_bytes"] for t in trials))
    return values, (inputs, data["sdk_sha256"])


def report(*series):
    print("Profile / schedule | reads per second | CPU µs per attempt | worst reader p99 µs")
    for profile in bench.load.PROFILES:
        for case in bench.load.CASES:
            print(profile, case, end=" ")
            for i in range(3):
                a, b = [[v[i] for values in series for v in values[profile, case, arm]]
                        for arm in (0, 1)]
                x, y = median(a), median(b)
                wins = sum(j > k if i == 0 else j < k for k, j in zip(a, b))
                print(f"| {x:.2f} → {y:.2f} ({100*(y/x-1):+.2f}%, {wins}/{len(a)})", end=" ")
            print()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports", type=Path, default=HERE)
    parser.add_argument("--hashes", nargs=2, default=[OLD, NEW], metavar=("OLD", "NEW"))
    args = parser.parse_args()
    require(args.hashes[0] != args.hashes[1], "expected distinct builds")
    metadata = None
    for mode in ("pinned", "default"):
        series = []
        for prefix in ("", "reverse-"):
            values, current = collect(args.reports, prefix + mode + ".json",
                                      mode == "pinned", bool(prefix), args.hashes)
            if metadata is not None:
                require(metadata == current, "inconsistent inputs")
            metadata = current
            series.append(values)
            report(values)
        print(mode, "combined")
        report(*series)
