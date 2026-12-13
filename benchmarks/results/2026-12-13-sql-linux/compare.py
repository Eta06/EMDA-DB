"""Recompute per-schedule medians and pair wins from both Linux reports."""
import json
import sys
from pathlib import Path
from statistics import median


def check(valid, message):
    if not valid:
        raise ValueError(message)


def summarize(trials):
    base, candidate = "baseline", "candidate"
    check([t["arm"] for t in trials] == [base, candidate, candidate, base] * (len(trials) // 4),
          "unexpected order")
    arms = [[t for t in trials if t["arm"] == arm] for arm in (base, candidate)]
    print("peak MiB", [max(t["peak_bytes"] for t in group) / 2**20 for group in arms])
    for trial in trials:
        check(trial["limits"] == {"memory.max": "67108864", "memory.swap.max": "0",
                                  "cpu.max": "200000 100000"}, "limits")
        check(0 < trial["peak_bytes"] <= 2**26 and
              all(trial["events"][k] == 0 for k in ("oom", "oom_kill", "oom_group_kill")), "memory")
    for i, name in enumerate(("repeated", "alternating", "rotating_three")):
        for t in trials:
            cell = t["cells"][name]
            check(cell["mode"] == name and cell["requests"] == cell["verified"] == 5000
                  and cell["mismatches"] == 0 and cell["warmup"] == 128, "read mismatch")
            start, end = t["cpu_samples_us"][2*i:2*i+2]
            check(0 < start < end and abs((end-start)/5000 -
                  cell["server_cpu"]["ms_per_1k_req"]) < .001, "CPU delta")
        for metric, get in [
            ("rps", lambda c: c["throughput_rps"]),
            ("CPU", lambda c: c["server_cpu"]["ms_per_1k_req"]),
            ("p99", lambda c: c["latency_us"]["p99"]),
        ]:
            x, y = [[get(t["cells"][name]) for t in group] for group in arms]
            a, b = median(x), median(y)
            wins = sum(j > i if metric == "rps" else j < i for i, j in zip(x, y))
            print(f"{name:15} {metric:3} {a:.3f} {b:.3f} {(b/a-1)*100:+.2f}% {wins}/{len(x)}")


reports = [json.loads(Path(path).read_text()) for path in sys.argv[1:]]
for r in reports:
    for k in ("inputs", "sdk_sha256", "rows", "seed"):
        check(r[k] == reports[0][k], k)
    summarize(r["trials"])
if len(reports) > 1:
    print("Combined")
    summarize([t for r in reports for t in r["trials"]])
