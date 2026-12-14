"""Replay the short economy comparison, independent of the hourly gate."""
from pathlib import Path
from statistics import median
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
from scripts.benchmarks.kv_competitors import verify_soak as v

BINARY = "7f1b79e13024b3b089fae2b426e7a148732b02c9e138b6e73b9d51f9bd791bd9"
IMAGE = "python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d"


def review(path, wait):
    r = v.load_report(path)
    v.require(r["binary"] == BINARY and r["profile"] == "economy"
              and r["memory_mib"] == 64 and r["arenas"] == 2
              and (r["keys"], r["cycles"], r["interval"]) == (8192, 6, 5)
              and v.check_runtime(r, path)[1] == IMAGE, "wrong fixture")
    v.require(r.get("reclaim_wait_ms") == r.get("admission_wait_ms") == wait,
              "wrong wait configuration")
    load = r["load"]["result"]
    v.check_admission(load, "economy", wait)
    v.require(v.check_atomic(r), "missing atomic probes")
    before, after = (v.check_verification(r[phase]["result"], 8192, phase)
                     for phase in ("load", "restart"))
    v.require(before == after, "restart mismatch")
    peak, _ = v.check_cgroup(r["load"]["cgroup"], 64, "load")
    v.check_cgroup(r["restart"]["cgroup"], 64, "restart")
    _, reclaim, _ = v.check_reclaims(load["reclaims"], "economy", 6, "load")
    elapsed = load["elapsed_seconds"]
    v.require(elapsed >= 30 + sum(x["seconds"] for x in load["reclaims"]), "short run")
    workers = load["workers"]
    reads, writes, busy = v.check_workers(workers, "load")
    success = reads + writes
    kinds = v.workload_summary(workers, 8192, before[2], elapsed)
    cost = v.load_cost(r["load"]["cgroup"], success, writes)
    return (success, busy, success / elapsed, reclaim,
            max(x["worst_success_bucket_p99_us"] for x in kinds.values()) / 1000,
            max(lane[op]["max_us"] for lane in workers.values() for op in v.CRUD_ACTIONS) / 1000,
            peak / v.MIB, cost["cpu_usec_per_completion"])


if __name__ == "__main__":
    rows = {"default": [], "wait": []}
    print("trial completed busy ops/s reclaim_ms worst_p99_ms max_ms peak_MiB cpu_us/op")
    for n, arm in enumerate("ABBA" "BAAB", 1):
        name = "default" if arm == "A" else "wait"
        trial = f"{n}-{name}"
        row = review(HERE / (trial + ".json"), None if arm == "A" else 250)
        rows[name].append(row)
        print(trial, *(round(x, 3) for x in row))
    for name, data in rows.items():
        print(name, *(round(median(col), 3) for col in zip(*data)))

    print("timing trial, longest success (ms), lane, action, overlaps reclaim, overlapping maxima")
    for arm in ("ordinary", "default", "wait"):
        r = v.load_report(HERE / f"timing-{arm}.json")
        v.require(r["binary"] == BINARY and r["atomic_probe"] and v.check_atomic(r), "wrong timing run")
        profile = "ordinary" if arm == "ordinary" else "economy"
        v.require(r["profile"] == profile and r["cycles"] == 6 and r["keys"] == 8192
                  and r["interval"] == 5, "wrong timing workload")
        if arm != "ordinary":
            review(HERE / f"timing-{arm}.json", 250 if arm == "wait" else None)
        else:
            v.require(r["memory_mib"] == 512, "wrong ordinary memory")
            for phase in ("load", "restart"):
                v.check_cgroup(r[phase]["cgroup"], 512, phase)
            v.require(v.check_verification(r["load"]["result"], 8192, "load")
                      == v.check_verification(r["restart"]["result"], 8192, "restart"), "restart mismatch")
        load = r["load"]["result"]
        v.check_workers(load["workers"], arm)
        v.check_reclaims(load["reclaims"], profile, 6, arm)
        overlaps = v.check_timeline(load)
        us, lane, action = max((bucket["max_us"], lane, op)
                               for lane, ops in load["workers"].items()
                               for op, bucket in ops.items() if op != "busy")
        print(arm, us / 1000, lane, action, action in overlaps.get(lane, ()), overlaps)
