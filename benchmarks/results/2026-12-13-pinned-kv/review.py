"""Validate four balanced six-deployment schedules and print round medians."""

import hashlib
import json
from pathlib import Path
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from scripts.benchmarks.kv_competitors.report import ENGINES, resources, summarize  # noqa: E402
from scripts.benchmarks.kv_competitors.workload import (  # noqa: E402
    ReferenceModel, WorkloadSpec, generate_workload,
)

SERVER = "fa9b728bb9b28f228c15f32c3913d9132743b86c696f7c0e4b5b0118819f6498"


def verify_files(directory):
    paths = ["order.log"]
    for first in ENGINES:
        paths.append(f"first-{first}/table.md")
        paths.extend(f"first-{first}/{name}.json" for name in ENGINES)
    expected = {f"{hashlib.sha256((directory / path).read_bytes()).hexdigest()}  {path}"
                for path in paths}
    entries = (directory / "SHA256SUMS").read_text().splitlines()
    if len(entries) != len(paths) or set(entries) != expected:
        raise ValueError(f"checksum mismatch or missing records in {directory}")


def schedule(directory):
    events = [line.split() for line in (directory / "order.log").read_text().splitlines()]
    n = len(ENGINES)
    if len(events) != n * n or any(len(event) != 3 for event in events):
        raise ValueError("incomplete launch log")
    times = [event[2] for event in events]
    if times != sorted(set(times)):
        raise ValueError("launch times out of order")
    groups = []
    for start in range(0, len(events), n):
        block = events[start:start+n]
        names = [item[1] for item in block]
        if set(names) != set(ENGINES) or any(row[0] != f"results/{directory.name}/first-{names[0]}" for row in block):
            raise ValueError("invalid launch group")
        groups.append(names)
    if any(len(set(column)) != n for column in zip(*groups)):
        raise ValueError("positions not balanced")
    if len({pair for group in groups for pair in zip(group, group[1:])}) != n * (n - 1):
        raise ValueError("predecessors not balanced")
    return groups


def review(directory, configs):
    verify_files(directory)
    clients, size = map(int, directory.name.split("-"))
    if clients not in (1, 4) or size not in (64, 4096):
        raise ValueError("unexpected cell")
    rows = {name: [] for name in ENGINES}
    costs = {name: [] for name in ENGINES}
    spec = WorkloadSpec(clients=clients, ops_per_client=1000,
                        preload_keys_per_client=256, value_bytes=size)
    plan = generate_workload(spec)
    oracle = ReferenceModel.compile(plan)
    expected = dict(spec.to_dict(), digest_sha256=plan.digest_sha256,
                    preload_total_ops=oracle.preload_count, timed_total_ops=clients * 1000,
                    timed_op_counts=dict(plan.op_counts), timed_get_hits=oracle.timed_get_hits,
                    timed_get_misses=oracle.timed_get_misses, expected_final_live_keys=len(oracle.final_live),
                    expected_final_deleted_keys=len(oracle.final_deleted))
    observed = set()
    for group in schedule(directory):
        folder = directory / f"first-{group[0]}"
        table = summarize(folder, include_driver=True, operations=True)
        if table != (folder / "table.md").read_text().strip():
            raise ValueError(f"table mismatch in {folder}")
        for name in group:
            data = json.loads((folder / f"{name}.json").read_text())
            run = data["benchmark"]
            stamp = (name, run["timestamp_utc"])
            if stamp in observed:
                raise ValueError("duplicate launch")
            observed.add(stamp)
            if name in ("ordinary", "economy") and data["sha256"] != SERVER:
                raise ValueError("wrong package")
            if (run["harness"]["silent_retries_allowed"] is not False
                    or run["harness"]["silent_skipping_allowed"] is not False
                    or run["harness"]["percentile_method"] != "nearest_rank"):
                raise ValueError("unexpected measurement policy")
            if run["workload"] != expected:
                raise ValueError("wrong workload")
            identity = [data.get(k) for k in ("sha256", "server_image", "server_runtime_image",
                                              "client_image", "container_limits", "project_caps")]
            profile = run["engine_profile"]
            identity.extend([data.get("server_version"), profile["driver_version"], profile["engine_version"],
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

    label = "client" if clients == 1 else "clients"
    print(f"## {clients} {label}, {size} B per value\n")
    print(f"[Raw launch schedule]({directory.name}/order.log)\n")
    print(f"Each launch timed {clients*1000:,} requests including {plan.op_counts['get']:,} reads.\n")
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
    print("\n| Deployment | Write share of call time | Write mean µs | GET mean µs | Worst call ms |")
    print("|---|---:|---:|---:|---:|")
    for name, samples in rows.items():
        durations = []
        for sample in samples:
            lat = sample["latency_us"]
            writes = [lat[k] for k in ("insert", "overwrite", "delete")]
            write_us = sum(v["mean_us"] * v["count"] for v in writes)
            read_us = lat["get"]["mean_us"] * lat["get"]["count"]
            durations.append((100 * write_us / (write_us + read_us),
                              write_us / sum(v["count"] for v in writes),
                              lat["get"]["mean_us"], lat["overall"]["max_us"]))
        share, write, read, _ = map(median, zip(*durations))
        worst = max(row[-1] for row in durations) / 1000
        print(f"| {name} | {share:.1f}% | {write:,.0f} | {read:,.0f} | {worst:,.1f} |")

    print("\n| Paired throughput wins | " + " | ".join(ENGINES) + " |")
    print("|---|" + "---:|" * len(ENGINES))
    for name in ("ordinary", "economy"):
        cells = []
        for other in ENGINES:
            wins = sum(a > b for a, b in zip(rates[name], rates[other]))
            cells.append(f"{wins}/{len(rows[name])}" if name != other else "—")
        print(f"| {name} | " + " | ".join(cells) + " |")


if __name__ == "__main__":
    root = Path(__file__).parent
    configs = {}
    print("# Durable KV across six deployments")
    for cell in ("1-64", "4-64", "1-4096", "4-4096"):
        print()
        review(root / cell, configs)
