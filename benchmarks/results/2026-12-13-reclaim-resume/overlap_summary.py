"""Reconcile every reported busy reply with worker counts by data type."""
import json
from pathlib import Path
import sys

from scripts.benchmarks.kv_competitors import verify_soak as verify


def summarize(path):
    rows = [json.loads(line) for line in Path(path).read_text().splitlines()]
    policies = [(r["profile"], r["wait_ms"]) for r in rows]
    verify.require(policies == [("economy", i) for i in (0, 250, 250, 0)] + [("ordinary", 0)], "order")
    binaries = {r["binary"] for r in rows}
    verify.require(len(binaries) == 1 and verify.is_sha256(binaries.pop()), "binary")
    for row in rows:
        workers = row["workers"]
        verify.require(row["verified_per_phase"] == 384 and row["elapsed_seconds"] >= 5, "coverage")
        reads, writes, refusals = verify.check_workers(workers, "load")
        _, median, longest = verify.check_reclaims(row["reclaims"], row["profile"], 5, "load")
        outcomes = row["busy"]
        verify.require(all(type(v) is int and v > 0 for v in outcomes.values()), "invalid counts")
        verify.require(sum(outcomes.values()) == refusals, "busy count")
        for kind in ("kv", "document", "sql"):
            counted = sum(outcomes.get(kind + suffix, 0) for suffix in ("_overlap", "_outside"))
            actual = sum(lane.get("busy", {}).get("count", 0) for k, lane in workers.items()
                         if k.startswith(kind + "_"))
            verify.require(actual == counted, "lane mismatch")
        successful = [s for lane in workers.values() for k, s in lane.items() if k != "busy"]
        print(row["profile"], row["wait_ms"], reads + writes, refusals, outcomes, median, longest,
              max(s["max_us"] for s in successful) / 1000)


if __name__ == "__main__":
    summarize(sys.argv[1])
