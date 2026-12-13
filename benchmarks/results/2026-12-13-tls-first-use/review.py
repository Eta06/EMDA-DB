"""Verify the balanced order, timings and standalone library call counts."""
import csv
import json
from pathlib import Path
from statistics import median

root = Path(__file__).parent
p, m = "ecdsa_secp256r1_sha256", "mldsa65"
arms = ["package", "control", "handler", "ready"]


def require(valid, field):
    if not valid:
        raise ValueError(field)


def summarize():
    with (root / "library.csv").open() as f:
        timings = [{k: int(v) for k, v in row.items()} for row in csv.DictReader(f)]
    require(len(timings) == 16, "library count")
    fractions = []
    for row in timings:
        elapsed = row["alloc_ns"] + row["read_ns"]
        require(row["allocs"] == row["reads"] == 1 and min(row.values()) > 0, "unexpected library calls")
        require(elapsed <= row["first_ns"], "library times")
        fractions.append(elapsed / row["first_ns"])
    print("Standalone library medians (ms)\n")
    for key in ("first_ns", "alloc_ns", "read_ns"):
        print(f"- {key}: {median(t[key] for t in timings)/1e6:.3f}")
    print(f"- Median combined fraction: {median(fractions):.2%}\n")
    records = [json.loads(line) for line in (root / "sessions.jsonl").read_text().splitlines()]
    require([(r["signature"], r["arm"]) for r in records] ==
            [(sig, arms[(i+j) % 4]) for sig in (p, m, m, p) for i in range(4) for j in (0, 1, 3, 2)],
            "unbalanced or incomplete trials")
    for r in records:
        first, second = r["sessions"]
        require(all(type(t) is int and t > 0 for s in (first, second) for t in s.values()), "session timing")
        require(0 < r["ready"] < first["total"] - first["setup"] - first["get"]
                and first["total"] < second["total"] - second["setup"] - second["get"], "sequence")
        if r["arm"] in ("handler", "ready"):
            budget = r["ready"] if r["arm"] == "ready" else first["setup"]
            require(min(r["first"], r["second"]) > 0 and r["first"] + r["second"] <= budget, "fill timing")
        else:
            require(r["first"] is r["second"] is None, "unexpected provider probe")
    print("| Identity | Arm | READY ms | First setup ms | First fill ms | Next fill µs | Launch to GET ms | Second setup ms |")
    print("|---|---|---:|---:|---:|---:|---:|---:|")
    for sig, name in ((p, "P-256"), (m, "ML-DSA-65")):
        for arm in arms:
            group = [r for r in records if r["signature"] == sig and r["arm"] == arm]

            def med(get, divisor=1e6):
                series = list(map(get, group))
                return "—" if series[0] is None else f"{median(series)/divisor:.3f}"

            print("|", " | ".join([name, arm, med(lambda r: r["ready"]),
                  med(lambda r: r["sessions"][0]["setup"]), med(lambda r: r["first"]),
                  med(lambda r: r["second"], 1000), med(lambda r: r["sessions"][0]["total"]),
                  med(lambda r: r["sessions"][1]["setup"])]), "|")


if __name__ == "__main__":
    summarize()
