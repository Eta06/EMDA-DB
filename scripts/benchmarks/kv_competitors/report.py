"""Summarize one matched set of durable Docker lab reports as Markdown."""
import argparse
import json
from pathlib import Path

from .docker_lab import ENGINES

MODES = {"emda": "durable", "sqlite": "wal_full", "redis": "aof_always",
         "postgres": "durable", "mongodb": "journaled"}


def measure(sample):
    def field(file, key):
        return int(dict(line.split() for line in sample[file].splitlines())[key])

    traffic = []
    for line in sample["io.stat"].splitlines():
        fields = dict(pair.split("=", 1) for pair in line.split()[1:])
        traffic.append((int(fields["rbytes"]), int(fields["wbytes"])))
    return (field("cpu.stat", "usage_usec"), sum(r for r, _ in traffic),
            sum(w for _, w in traffic))


def resources(record, name, prefix):
    start = measure(record[prefix + "before"])
    end = record[prefix + "after"]
    cpu, read, written = [a - b for a, b in zip(measure(end), start)]
    events = dict(line.split() for line in end["memory.events"].splitlines())
    peak = int(end["memory.peak"])
    if min(cpu, read, written) < 0 or peak <= 0 or int(events["oom"]) or int(events["oom_kill"]):
        raise ValueError(f"{name} has invalid {prefix}resource measurements")
    return cpu, read, written, peak


def summarize(directory, *, include_driver=False):
    lines = [
        "| Profile | ops/s | p50 ms | p99 ms | Max ms | CPU s | Peak MiB | Read MiB | Written MiB |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    if include_driver:
        lines[0] = lines[0].replace("Peak MiB", "Peak bounds MiB")
    reference = None
    binary = None
    for name in ENGINES:
        record = json.loads((directory / f"{name}.json").read_text())
        run = record["benchmark"]
        plan = run["workload"]
        profile = run["engine_profile"]
        engine = "emda" if name in ("economy", "ordinary") else name
        if engine == "emda":
            binary = binary or record["sha256"]
            if not binary or record["sha256"] != binary:
                raise ValueError("EMDA binaries differ")
        signature = (plan, len(run["rounds"]), record["client_image"])
        if reference is None:
            reference = signature
        if (signature != reference or not run["rounds"] or record["name"] != name
                or record["clients"] != plan["clients"] or profile["engine"] != engine
                or profile["durability"]["mode"] != MODES[engine]
                or run["status"] != "ok" or profile["durability"]["durable_per_write"] is not True):
            raise ValueError(f"{name} has incompatible run metadata")
        for result in run["rounds"]:
            check = result["correctness"]
            if (check["mismatches"] != 0 or
                    check["inline_get_checks"] != plan["timed_op_counts"]["get"] or
                    check["final_live_keys_verified"] != plan["expected_final_live_keys"] or
                    check["final_deleted_keys_verified"] != plan["expected_final_deleted_keys"] or
                    (name == "sqlite" and check["reopen_storage_verified"] is not True)):
                raise ValueError(f"{name} has incomplete validation")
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
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--include-driver", action="store_true",
                        help="combine CPU and block I/O, bound simultaneous peak memory")
    args = parser.parse_args()
    print(summarize(args.directory, include_driver=args.include_driver))
