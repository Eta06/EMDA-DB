"""Check both short runs. Neither satisfies the one-hour endurance requirement."""
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
from scripts.benchmarks.kv_competitors import verify_soak as verify

names = ("a1", "b1", "b2", "a2", "no_wait", "ordinary")
require = verify.require


def summarize(name, profile, budget, result, cycles, peak):
    workers = result["workers"]
    reads, writes, busy = verify.check_workers(workers, name)
    verify.check_reclaims(result["reclaims"], profile, cycles, name)
    elapsed = result["elapsed_seconds"]
    require(verify.is_number(elapsed) and elapsed >= (16 if cycles == 8 else 5), "duration")
    if profile == "economy":
        info = verify.check_admission(result, profile, budget)
        queues = (info["statement"]["expired"], info["statement"]["full"],
                  info["transaction"]["expired"], info["transaction"]["full"], info["sql_storage_busy"])
    else:
        require(result.get("economy_admission") is None, "unexpected queues")
        queues = ()
    buckets = [b for lane in workers.values() for op, b in lane.items() if op != "busy"]
    by_kind = [sum(lane.get("busy", {}).get("count", 0) for key, lane in workers.items()
                   if key.startswith(kind + "_")) for kind in ("kv", "document", "sql")]
    print(name, round((reads + writes) / elapsed), busy, by_kind, queues,
          *(round(max(b[m] for b in buckets) / 1000, 3) for m in ("p99_us", "max_us")),
          round(peak, 2))


def check():
    mac = [json.loads(line) for line in (HERE / "mac.jsonl").read_text().splitlines()]
    require(len(mac) == len(names) and verify.is_sha256(mac[0]["binary"]), "Mac samples")
    runtime = None
    for name, row in zip(names, mac):
        profile = "ordinary" if name == "ordinary" else "economy"
        budget = 250 if name.startswith("b") else None
        wait = 250 if name in names[:4] else None
        require((row["profile"], row["wait_ms"], row["budget"], row["verified_per_phase"],
                 row["binary"]) == (profile, wait or 0, budget, 384, mac[0]["binary"]), name)
        require(sum(row["busy"].values()) == verify.check_workers(row["workers"], name)[2], name)
        print("mac", end=" ")
        summarize(name, profile, budget, dict(row, economy_admission=row["admission"]),
                  5, max(row["rss_kib"]) / 1024)
        runtime = linux(name, profile, budget, wait, runtime)


def linux(name, profile, budget, wait, runtime):
    binary = (HERE / "binary.sha256").read_text().strip()
    require(verify.is_sha256(binary), "Linux SHA-256")
    report = verify.load_report(HERE / "reports" / (name + ".json"))
    memory = 512 if profile == "ordinary" else 64
    required = dict(profile=profile, memory_mib=memory, keys=2048, cycles=8,
                    interval=2, binary=binary, arenas=None if profile == "ordinary" else 2)
    require(required.items() <= report.items() and report.get("reclaim_wait_ms") == wait
            and report.get("admission_wait_ms") == budget, name + " configuration")
    current = verify.check_runtime(report, name)
    require(current and current[0] == "python" and runtime in (None, current), "runtime")
    load, restart = report["load"], report["restart"]
    result = load["result"]
    require(verify.check_verification(result, 2048, name) ==
            verify.check_verification(restart["result"], 2048, name), "restart")
    peak, _ = verify.check_cgroup(load["cgroup"], memory, name)
    verify.check_cgroup(restart["cgroup"], memory, name)
    print("linux", end=" ")
    summarize(name, profile, budget, result, 8, peak / 2**20)
    return current


if __name__ == "__main__":
    check()
