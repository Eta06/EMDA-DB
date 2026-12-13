"""Validate one complete six-deployment balanced order and print round medians."""

import json
from pathlib import Path
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from scripts.benchmarks.kv_competitors.report import ENGINES, resources, summarize  # noqa: E402
from scripts.benchmarks.kv_competitors.workload import WorkloadSpec, generate_workload  # noqa: E402

SERVER = "fa9b728bb9b28f228c15f32c3913d9132743b86c696f7c0e4b5b0118819f6498"


def schedule(directory):
    events = [line.split() for line in (directory / "order.log").read_text().splitlines()]
    n = len(ENGINES)
    if len(events) != n * n or any(len(event) != 3 for event in events):
        raise ValueError("incomplete launch log")
    groups = []
    for start in range(0, len(events), n):
        block = events[start:start+n]
        names = [item[1] for item in block]
        if set(names) != set(ENGINES) or any(row[0] != f"results/first-{names[0]}" for row in block):
            raise ValueError("invalid launch group")
        groups.append(names)
    if any(len(set(column)) != n for column in zip(*groups)):
        raise ValueError("positions not balanced")
    if len({pair for group in groups for pair in zip(group, group[1:])}) != n * (n - 1):
        raise ValueError("predecessors not balanced")
    return groups


def review(directory):
    rows = {name: [] for name in ENGINES}
    costs = {name: [] for name in ENGINES}
    plan = generate_workload(WorkloadSpec(clients=1, ops_per_client=1000,
                                          preload_keys_per_client=256, value_bytes=64))
    configs = {}
    for group in schedule(directory):
        folder = directory / f"first-{group[0]}"
        table = summarize(folder, include_driver=True, operations=True)
        if table != (folder / "table.md").read_text().strip():
            raise ValueError(f"table mismatch in {folder}")
        for name in group:
            data = json.loads((folder / f"{name}.json").read_text())
            run = data["benchmark"]
            if name in ("ordinary", "economy") and data["sha256"] != SERVER:
                raise ValueError("wrong package")
            if run["workload"]["digest_sha256"] != plan.digest_sha256:
                raise ValueError("wrong workload")
            identity = [data.get(k) for k in ("sha256", "server_image", "server_runtime_image",
                                              "client_image", "container_limits", "project_caps")]
            profile = run["engine_profile"]
            identity.extend([run["workload"], profile["driver_version"], profile["engine_version"],
                             profile["transport"]["kind"], profile["durability"]["requested"]])
            if (data["budget"] != "equal-total" or len(run["rounds"]) != 1
                    or identity != configs.setdefault(name, identity)):
                raise ValueError(f"{name} configuration changed")
            groups = [resources(data, name, "client_")]
            if name != "sqlite":
                groups.append(resources(data, name, ""))
            cpu, read, written, peaks = zip(*groups)
            costs[name].append((sum(cpu)/1e6, sum(read)/2**20, sum(written)/2**20,
                                max(peaks)/2**20, sum(peaks)/2**20))
            rows[name].append(run["rounds"][0])

    print("| Deployment | Median ops/s | Range | GET p50 µs | Overwrite p50 µs | Overall p99 µs |")
    print("|---|---:|---:|---:|---:|---:|")
    rates = {}
    for name, samples in rows.items():
        def latency(kind, percentile):
            return median(r["latency_us"][kind][percentile] for r in samples)

        values = [r["throughput"]["wall_ops_per_sec"] for r in samples]
        rates[name] = values
        print(f"| {name} | {median(values):,.0f} | {min(values):,.0f}–{max(values):,.0f} | "
              f"{latency('get', 'p50_us'):,.0f} | {latency('overwrite', 'p50_us'):,.0f} | "
              f"{latency('overall', 'p99_us'):,.0f} |")
    print("\n| Deployment | CPU s | Read MiB | Written MiB | Peak bounds MiB |")
    print("|---|---:|---:|---:|---:|")
    for name, samples in costs.items():
        cpu, read, written, lower, upper = map(median, zip(*samples))
        print(f"| {name} | {cpu:.2f} | {read:.2f} | {written:.2f} | {lower:.2f}–{upper:.2f} |")
    print("\nThroughput wins within the same block of six launches\n")
    for name in ("ordinary", "economy"):
        for other in ENGINES:
            if other != name:
                wins = sum(a > b for a, b in zip(rates[name], rates[other]))
                print(f"- {name} over {other} {wins}/{len(rows[name])}")


if __name__ == "__main__":
    review(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent)
