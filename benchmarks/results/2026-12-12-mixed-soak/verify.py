"""Recheck the two archived disk trials and derive the per-model table."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BINARY = "d2791be549cd433776b61f1dd8826558ae7ee2e4908b13a496126936befdeab5"


def check(ok, what):
    if not ok:
        raise ValueError(what)


def table(profile):
    doc = json.loads((ROOT / (profile + ".json")).read_text())
    check(doc["profile"] == profile and doc["binary"] == BINARY, "wrong build or profile")
    check((doc["keys"], doc["cycles"], doc["interval"], doc["memory_mib"]) ==
          (8192, 20, 15, 64), "wrong test configuration")
    check(doc["arenas"] == (2 if profile == "economy" else None), "allocator")
    result = doc["load"]["result"]
    check(result["elapsed_seconds"] >= 300 and result["verified"] == 24576, "short run")
    check(len(result["workers"]) == 6, "lane count")
    check(len(result["reclaims"]) == (20 if profile == "economy" else 0), "maintenance")
    for key in ("verified", "model_sha256", "missing"):
        check(doc["restart"]["result"][key] == result[key], "restart " + key)
    for phase in ("load", "restart"):
        usage = doc[phase]["cgroup"]
        events = dict(line.split() for line in usage["memory.events"].splitlines())
        check(int(events["oom"]) == int(events["oom_kill"]) == 0, "OOM")
        check(int(usage["memory.peak"]) <= 64 * 2**20, "memory peak")
        stats = dict(line.split() for line in usage["memory.stat"].splitlines())
        check(int(stats["shmem"]) == 0, "unexpected shared memory")
    check(len(doc["load"]["history"]) >= 29, "missing samples")
    for kind in ("kv", "document", "sql"):
        lanes = [result["workers"][f"{kind}_{i}"] for i in range(2)]
        writes = ("insert", "update", "delete")
        check(all(t[a]["count"] > 0 for t in lanes for a in (*writes, "read")), "no progress")
        reads = sum(t["read"]["count"] for t in lanes)
        acks = sum(t[a]["count"] for t in lanes for a in writes)
        busy = sum(t.get("busy", {}).get("count", 0) for t in lanes)
        worst = max(t[a]["p99_us"] for t in lanes for a in (*writes, "read"))
        print(f"| [{profile}]({profile}.json) {kind} | {reads:,} | {acks:,} | {busy:,} | {worst/1000:.3f} |")


if __name__ == "__main__":
    for name in ("ordinary", "economy"):
        table(name)
