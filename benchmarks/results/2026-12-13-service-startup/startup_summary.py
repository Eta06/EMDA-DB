"""Validate the six startup records and show the median per service."""
import json
from pathlib import Path
from statistics import median
import sys

def summarize(folder):
    print("| Profile | TCP probe ms | Query probe ms | Idle CPU ms | End memory MiB |")
    print("|---|---:|---:|---:|---:|")
    for engine in ("ordinary", "economy", "redis", "postgres", "mongodb", "sqlite"):
        data = json.loads((folder / f"{engine}.json").read_text())
        evidence = data["startup_idle"]
        samples = evidence["samples"]
        if data["name"] != engine or data["budget"] != "equal-total":
            raise ValueError(engine)
        if engine == "sqlite":
            if evidence["status"] != "not_applicable" or samples or not evidence["reason"]:
                raise ValueError(engine)
            print("| sqlite | N/A | N/A | N/A | N/A |")
            continue
        if (evidence["status"] != "ok" or len(samples) != 3 or
                evidence["requested_samples"] != 3 or evidence["requested_idle_seconds"] != 5):
            raise ValueError(engine)
        values = []
        for sample in samples:
            ready, query = sample["process_ready_ns"], sample["first_query_ns"]
            idle = sample["idle"]
            cpu = idle["cpu_usage_delta_usec"]
            memory = idle["memory_current_after_bytes"]
            if not (0 < ready < query and idle["duration_ns"] >= 5_000_000_000
                    and cpu >= 0 and memory > 0 and idle["memory_current_before_bytes"] > 0):
                raise ValueError(engine)
            values.append((ready / 1e6, query / 1e6, cpu / 1000, memory / 2**20))
        print(f"| {engine} | " + " | ".join(f"{median(col):.2f}" for col in zip(*values)) + " |")

if __name__ == "__main__":
    summarize(Path(sys.argv[1]))
