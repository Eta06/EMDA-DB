"""Check the archived Linux trial and report medians across launches."""
import gzip
import json
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def validate(row, mode, replay):
    load, verify = row["load"], row["verify"]
    check(load["exit"] == 137 and verify["exit"] == 0, "wrong shutdown")
    check(verify["verified"] == (51201 if mode == "insert" else 257), "incomplete recovery")
    check(load["replays"] == replay * 3, "unexpected replay count")
    for phase in (load, verify):
        for name, cap in (("memory", 128), ("server", 64)):
            m = phase[name]
            check(m["limit_mib"] == cap and m["peak"] >= m["current"] > 0, "invalid memory")
            check(all(m["events"][key] == 0 for key in ("oom", "oom_kill", "oom_group_kill")), "OOM")
    lanes = load["lanes_ns"]
    check(len(lanes) == 4 and all(len(lane) == 800 for lane in lanes), "wrong lane size")
    check(all(sum(lane) <= load["elapsed_ns"] for lane in lanes), "impossible elapsed")
    times = sorted(t for lane in lanes for t in lane)
    check(times[0] > 0 and len(times) == load["calls"], "invalid request times")
    check([times[i] for i in (1599, 3167, -1)] ==
          [load[name] for name in ("p50_ns", "p99_ns", "max_ns")], "wrong percentiles")
    check(sum(n > 50_000_000 for n in times) == load["over50"], "wrong slow count")
    check(load["keys_s"] == 51200 * 1e9 / load["elapsed_ns"], "wrong throughput")


def main():
    with gzip.open(ROOT / "runs.jsonl.gz", "rt") as f:
        header, *rows = map(json.loads, f)
    check(header["binary"] == "bf630693ad7f2d2fd45b610b29fda4b3b2cbdfbad0e61940ff5998664a5c4a70",
          "unexpected executable")
    check(header["pairs"] == 4 and header["mib"] == 64 and len(rows) == 16, "incomplete run")
    print(header)
    cells = {}
    for i, row in enumerate(rows):
        pair = i // 4
        mode = ("overwrite", "insert")[i // 2 % 2 ^ pair % 2]
        replay = i % 2 ^ int(pair in (1, 2))
        check((row["pair"], row["mode"], row["replay"]) == (pair, mode, replay), "wrong order")
        validate(row, mode, replay)
        cells.setdefault((mode, replay), []).append(row["load"])
    print("mode replay keys/s p50_ms p99_ms max_ms total_over50 server_cpu_ms server_anon_MiB client_peak_MiB")
    for key, entries in cells.items():
        print(*key, round(median(e["keys_s"] for e in entries)),
              *(round(median(e[k] for e in entries) / 1e6, 2) for k in ("p50_ns", "p99_ns", "max_ns")),
              sum(e["over50"] for e in entries),
              round(median(int(dict(line.split() for line in e["server"]["cpu"].splitlines())["usage_usec"])
                           for e in entries) / 1000),
              round(median(e["server"]["anon"] for e in entries) / 2**20, 2),
              round(median(e["memory"]["peak"] for e in entries) / 2**20, 2))
    for phase in ("load", "verify"):
        peaks = [row[phase]["server"]["peak"] for row in rows]
        print(phase, "server peak bytes", min(peaks), max(peaks), "over cap", sum(p > 64 << 20 for p in peaks))
    print("verified", sum(row["verify"]["verified"] for row in rows))


if __name__ == "__main__":
    main()
