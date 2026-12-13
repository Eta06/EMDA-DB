"""Verify both digests, model counts, memory and commit counters before comparing."""
from pathlib import Path
import json
import math
from statistics import median

ROOT = Path(__file__).resolve().parent


def check(row, args):
    pair, size, arm, ops = args
    hashes = {name: sha for sha, name in
              (line.split() for line in (ROOT / "servers.sha256").read_text().splitlines())}
    if len(set(hashes.values())) != 2 or row["binary"] != hashes[arm + "-server"]:
        raise ValueError("unexpected binary")
    if tuple(row[k] for k in ("pair", "size", "arm", "ops")) != args:
        raise ValueError("trial order")
    if row["spec"] != dict(ops=[ops // 4] * 4, pool=32, value_bytes=size,
                           pattern="steady", burst=20, gap_ms=20, seed=pair + 1):
        raise ValueError("workload")
    phases = row["phases"]
    live = 128 + ops // 5
    if phases["seed"]["result"] != {"writes": live} or phases["restart"]["result"] != {
            "final_live": live, "final_absent": ops // 5}:
        raise ValueError("verification totals")
    load = phases["load"]["result"]
    if (load["ops"], load["writes"], load["reads_verified"]) != (ops, 3 * ops // 5, 2 * ops // 5):
        raise ValueError("write or read count")
    if not (load["active_s"] > 0 and math.isclose(load["ops_per_sec"] * load["active_s"], ops)
            and load["resources"]["cpu_us_per_op"] > 0):
        raise ValueError("timing")
    for k, share in (("get", 2), ("insert", 1), ("delete", 1), ("overwrite", 1), ("write", 3)):
        lat = load["latency"][k]
        if lat["n"] != ops * share // 5 or not 0 < lat["p50_us"] <= lat["p95_us"] <= lat["p99_us"] <= lat["max_us"]:
            raise ValueError(k)
    for phase, count in (("seed", live), ("load", load["writes"]), ("restart", 0)):
        p = phases[phase]
        if not (0 < p["peak"] <= 64 << 20 and p["rss_kib"] > 0) or any(
                p["events"][k] for k in ("oom", "oom_kill", "oom_group_kill")):
            raise ValueError("memory limit")
        s = p["stats"]
        if (not s["group_commit"] or s["grouped_records"] + s["single_commits"] != count
                or not 0 <= s["group_syncs"] <= s["grouped_records"]
                or bool(s["group_syncs"]) != bool(s["grouped_records"])
                or any(s[k] for k in ("failed_groups", "worker_errors", "refused", "queue_rejections"))):
            raise ValueError((phase, count, s))


def metrics(row):
    p = row["phases"]["load"]
    m = p["result"]
    return (m["ops_per_sec"], m["latency"]["write"]["p50_us"], m["latency"]["write"]["p99_us"],
            m["latency"]["get"]["p99_us"], m["resources"]["cpu_us_per_op"],
            p["rss_kib"] / 1024, p["peak"] / 2**20, p["stats"]["group_syncs"] + p["stats"]["single_commits"])


if __name__ == "__main__":
    from run import schedule
    pairs = {}
    with (ROOT / "smoke.jsonl").open() as stream:
        for line, args in zip(stream, schedule(True), strict=True):
            check(json.loads(line), args)
    with (ROOT / "runs.jsonl").open() as stream:
        for line, args in zip(stream, schedule(), strict=True):
            row = json.loads(line)
            check(row, args)
            i, size, arm, _ = args
            pairs[size, i, arm] = metrics(row)
    print("| Bytes | Metric | Base | Buffer | Paired change | Buffer wins |")
    print("|---:|---|---:|---:|---:|---:|")
    for size in (64, 65536):
        for j, name in enumerate(("Ops/s", "Write p50 µs", "Write p99 µs", "GET p99 µs",
                                  "CPU µs/op", "RSS MiB", "Cgroup MiB", "Commits")):
            a, b = ([pairs[size, i, arm][j] for i in range(8)] for arm in ("base", "buffer"))
            wins = sum(y > x if j == 0 else y < x for x, y in zip(a, b))
            delta = median((y / x - 1) * 100 for x, y in zip(a, b))
            print(f"| {size} | {name} | {median(a):.2f} | {median(b):.2f} | {delta:+.1f}% | {wins}/8 |")
