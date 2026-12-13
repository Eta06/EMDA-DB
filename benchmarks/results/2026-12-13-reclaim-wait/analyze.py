"""Validate the short paired reclaim experiment separately from hour-long endurance."""
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
from scripts.benchmarks.kv_competitors import verify_soak as verify

binary = (HERE / "binary.sha256").read_text().strip()
verify.require(verify.is_sha256(binary), "expected binary SHA-256")
runtime = None
for name in ("baseline1", "wait1", "wait2", "baseline2", "ordinary"):
    report = verify.load_report(HERE / "reports" / (name + ".json"))
    profile = "ordinary" if name == "ordinary" else "economy"
    memory = 512 if profile == "ordinary" else 64
    required = dict(profile=profile, memory_mib=memory, keys=2048, cycles=8,
                    interval=2, binary=binary, arenas=None if profile == "ordinary" else 2)
    if name.startswith("wait"):
        required["reclaim_wait_ms"] = 250
    else:
        verify.require("reclaim_wait_ms" not in report, "expected default policy")
    verify.require(required.items() <= report.items(), name + " configuration")
    current = verify.check_runtime(report, name)
    verify.require(current and current[0] == "python" and runtime in (None, current), "runtime")
    runtime = current
    load, restart = report["load"], report["restart"]
    result = load["result"]
    verify.require(verify.check_verification(result, 2048, name) ==
                   verify.check_verification(restart["result"], 2048, name), "restart")
    peak, _ = verify.check_cgroup(load["cgroup"], memory, name)
    verify.check_cgroup(restart["cgroup"], memory, name)
    operations = result["workers"]
    reads, writes, busy = verify.check_workers(operations, name)
    count, median, maximum = verify.check_reclaims(result["reclaims"], profile, 8, name)
    elapsed = result["elapsed_seconds"]
    verify.require(verify.is_number(elapsed) and elapsed >= 16, "load duration")
    success = [bucket for lane in operations.values()
               for action, bucket in lane.items() if action != "busy"]
    by_kind = {k: sum(lane.get("busy", {}).get("count", 0) for lane_name, lane in operations.items()
                      if lane_name.startswith(k + "_")) for k in ("kv", "document", "sql")}
    print(name, reads, writes, busy, by_kind, "ops/s", round((reads + writes)/elapsed),
          "peak MiB", round(peak / 2**20, 2), "reclaims", count, median, maximum,
          "largest success bucket p99 and max ms",
          *(round(max(b[m] for b in success) / 1000, 2) for m in ("p99_us", "max_us")))
