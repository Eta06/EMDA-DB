"""Summarize one matched set of durable Docker lab reports as Markdown."""
import argparse
import json
import math
import re
from pathlib import Path
from statistics import median

from .docker_lab import ENGINES
from .stats import aggregate_rounds, compute_wall_throughput

MODES = {"emda": "durable", "sqlite": "wal_full", "redis": "aof_always",
         "postgres": "durable", "mongodb": "journaled"}


def measure(sample):
    def field(file, key):
        return int(dict(line.split() for line in sample[file].splitlines())[key])

    traffic = {}
    for line in sample["io.stat"].splitlines():
        device, *pairs = line.split()
        fields = dict(pair.split("=", 1) for pair in pairs)
        if device in traffic:
            raise ValueError(f"duplicate I/O device {device}")
        traffic[device] = (int(fields["rbytes"]), int(fields["wbytes"]))
    return field("cpu.stat", "usage_usec"), traffic, int(sample["memory.peak"])


def resources(record, name, prefix):
    start_cpu, start_io, start_peak = measure(record[prefix + "before"])
    end = record[prefix + "after"]
    end_cpu, end_io, peak = measure(end)
    events = dict(line.split() for line in end["memory.events"].splitlines())
    if (not 0 <= start_cpu <= end_cpu or not 0 < start_peak <= peak
            or int(events["oom"]) or int(events["oom_kill"])):
        raise ValueError(f"{name} has invalid {prefix}resource measurements")
    # A busy device can hide a reset or missing counter on another device.
    read = written = 0
    for device in start_io.keys() | end_io.keys():
        r0, w0 = start_io.get(device, (0, 0))
        r1, w1 = end_io.get(device, (0, 0))
        if not 0 <= r0 <= r1 or not 0 <= w0 <= w1:
            raise ValueError(f"{name} has invalid {prefix}I/O counters for {device}")
        read += r1 - r0
        written += w1 - w0
    return end_cpu - start_cpu, read, written, peak


def validate_timings(run, name):
    plan = run["workload"]
    counts = dict(plan["timed_op_counts"], overall=plan["timed_total_ops"],
                  get_hit=plan["timed_get_hits"], get_miss=plan["timed_get_misses"])
    if (counts["overall"] != plan["clients"] * plan["ops_per_client"]
            or counts["overall"] != sum(plan["timed_op_counts"].values())
            or counts["get_hit"] + counts["get_miss"] != counts["get"]):
        raise ValueError(f"{name} has inconsistent operation counts")
    for index, result in enumerate(run["rounds"]):
        if result["round_index"] != index:
            raise ValueError(f"{name} has missing or repeated rounds")
        rate = result["throughput"]
        if rate != compute_wall_throughput(counts["overall"], rate["wall_ns"]):
            raise ValueError(f"{name} has inconsistent wall timing")
        for category, n in counts.items():
            sample = result["latency_us"][category]
            if not n:
                if sample is not None:
                    raise ValueError(f"{name} has unexpected {category} samples")
                continue
            if not sample or sample["count"] != n:
                raise ValueError(f"{name} has missing {category} samples")
            values = [sample[key] for key in ("min_us", "p50_us", "p95_us", "p99_us", "max_us")]
            if (not all(math.isfinite(v) and v >= 0 for v in values) or sorted(values) != values
                    or not values[0] <= sample["mean_us"] <= values[-1]):
                raise ValueError(f"{name} has invalid {category} latency")
            if round(sample["max_us"] * 1000) > rate["wall_ns"]:
                raise ValueError(f"{name} has a {category} request longer than the round")
        # Each client issues one synchronous request at a time. Their summed
        # durations must fit inside clients × wall time, even with overlap.
        # The recorded mean is rounded to the nearest nanosecond.
        mean_ns = round(result["latency_us"]["overall"]["mean_us"] * 1000)
        if (2 * mean_ns - 1) * counts["overall"] > 2 * plan["clients"] * rate["wall_ns"]:
            raise ValueError(f"{name} has insufficient wall time for recorded latencies")
        # Every request contributes the same duration to its category and
        # parent. Rounded means allow up to one ns per request in the sum.
        latency = result["latency_us"]
        for parent, keys in (("overall", ("get", "insert", "overwrite", "delete")),
                             ("get", ("get_hit", "get_miss"))):
            total = latency[parent]
            if total is None:
                continue
            parts = [latency[key] for key in keys if latency[key] is not None]
            subtotal = sum(round(p["mean_us"] * 1000) * p["count"] for p in parts)
            duration = round(total["mean_us"] * 1000) * total["count"]
            if (not parts or total["min_us"] != min(p["min_us"] for p in parts)
                    or total["max_us"] != max(p["max_us"] for p in parts)
                    or abs(subtotal - duration) > total["count"]):
                raise ValueError(f"{name} has inconsistent {parent} breakdown")
    # Per-operation timestamps are not archived, so pooled quantiles cannot
    # be reconstructed. Verify all round aggregates used in the table.
    expected = aggregate_rounds(run["rounds"], {})
    del expected["pooled_latency_us"]
    if any(run["summary"][k] != v for k, v in expected.items()):
        raise ValueError(f"{name} summary does not match round timings")


def operation_rows(name, rounds):
    """Use validated round statistics without estimating pooled quantiles."""
    for kind in ("get", "get_hit", "get_miss", "insert", "overwrite", "delete"):
        samples = [r["latency_us"][kind] for r in rounds]
        if samples[0] is None:
            continue  # validate_timings enforces the same workload in each round.
        count = samples[0]["count"]
        p50 = median(s["p50_us"] for s in samples)
        p99 = median(s["p99_us"] for s in samples)
        worst = max(s["max_us"] for s in samples)
        yield f"| {name} | {kind} | {count} | {p50:.2f} | {p99:.2f} | {worst:.2f} |"


def summarize(directory, *, include_driver=False, operations=False):
    details = []
    lines = [
        "| Profile | ops/s | p50 ms | p99 ms | Max ms | CPU s | Peak MiB | Read MiB | Written MiB |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    if include_driver:
        lines[0] = lines[0].replace("Peak MiB", "Peak bounds MiB")
    reference = None
    binary = None
    runtime = None
    for name in ENGINES:
        record = json.loads((directory / f"{name}.json").read_text())
        run = record["benchmark"]
        plan = run["workload"]
        profile = run["engine_profile"]
        engine = "emda" if name in ("economy", "ordinary") else name
        if engine == "emda":
            fields = ("server_runtime", "server_runtime_image", "server_version")
            current = tuple(record.get(key) for key in fields)
            if any(key in record for key in fields):
                label, image, version = current
                if (label not in ("python", "debian") or not isinstance(image, str) or
                        not re.fullmatch(label + r"@sha256:[a-f0-9]{64}", image) or
                        not isinstance(version, str) or not version.startswith("emda-server ")):
                    raise ValueError(f"{name} has incomplete runtime metadata")
            # Both absent is allowed for historical pairs. Do not infer an
            # image for a missing half, or compare against today's pins.
            if runtime is not None and current != runtime:
                raise ValueError("EMDA server runtimes differ")
            runtime = current
            binary = binary or record["sha256"]
            if not binary or record["sha256"] != binary:
                raise ValueError("EMDA binaries differ")
        budget = record.get("budget", "legacy")
        if "budget" in record or "container_limits" in record:
            if budget not in ("equal-total", "per-container"):
                raise ValueError(f"{name} has unknown resource budget")
            expected = (["--cpus=4", "--memory=1024m", "--memory-swap=1024m"]
                        if name == "sqlite" and budget == "equal-total"
                        else ["--cpus=2", "--memory=512m", "--memory-swap=512m"])
            if record.get("container_limits") != expected:
                raise ValueError(f"{name} has inconsistent resource limits")
        signature = (plan, len(run["rounds"]), record["client_image"], budget)
        if reference is None:
            reference = signature
        if (signature != reference or not run["rounds"] or record["name"] != name
                or record["clients"] != plan["clients"] or profile["engine"] != engine
                or profile["durability"]["mode"] != MODES[engine]
                or run["status"] != "ok" or profile["durability"]["durable_per_write"] is not True):
            raise ValueError(f"{name} has incompatible run metadata")
        validate_timings(run, name)
        for result in run["rounds"]:
            check = result["correctness"]
            if (check["mismatches"] != 0 or
                    check["inline_get_checks"] != plan["timed_op_counts"]["get"] or
                    check["final_live_keys_verified"] != plan["expected_final_live_keys"] or
                    check["final_deleted_keys_verified"] != plan["expected_final_deleted_keys"] or
                    (name == "sqlite" and check["reopen_storage_verified"] is not True)):
                raise ValueError(f"{name} has incomplete validation")
        if operations:
            details.extend(operation_rows(name, run["rounds"]))
        client = resources(record, name, "client_")
        cpu, read, written, peak = (client if name == "sqlite" else resources(record, name, ""))
        peak_label = f"{peak/2**20:.2f}"
        if include_driver and name != "sqlite":
            cpu += client[0]
            read += client[1]
            written += client[2]
            # Independent high-water marks need not occur at the same instant.
            peak_label = f"{max(peak, client[3])/2**20:.2f}–{(peak + client[3])/2**20:.2f}"
        summary = run["summary"]
        latency = summary["median_round_overall_us"]
        lines.append(
            f"| {name} | {summary['median_wall_ops_per_sec']:.0f} | "
            f"{latency['p50_us']/1000:.3f} | {latency['p99_us']/1000:.3f} | "
            f"{latency['max_us']/1000:.2f} | {cpu/1e6:.2f} | {peak_label} | "
            f"{read/2**20:.2f} | {written/2**20:.2f} |"
        )
    if operations:
        lines.extend([
            "",
            "| Profile | Operation | Count/round | Median p50 µs | Median p99 µs | Worst µs |",
            "|---|---|---:|---:|---:|---:|",
            *details,
        ])
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--include-driver", action="store_true",
                        help="combine CPU and block I/O, bound simultaneous peak memory")
    parser.add_argument("--operations", action="store_true",
                        help="append per-operation round medians and worst observed latency")
    args = parser.parse_args()
    print(summarize(args.directory, include_driver=args.include_driver, operations=args.operations))
