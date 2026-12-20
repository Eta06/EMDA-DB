"""Check the 24-cycle diagnostic and correlate calls in Linux CLOCK_MONOTONIC time."""
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
from scripts.benchmarks.kv_competitors import verify_soak as v

SERVER = "d883f5718098e72d708974220149f821e1f390d7eeba79a2e814709b419701d9"
MS = 1_000_000


def read(name):
    return v.load_report(HERE / (name + ".json"))


def overlap(span, intervals):
    a, b = span[:2]
    return max((max(0, min(b, y) - max(a, x)) for x, y, *_ in intervals), default=0)


def check(profile, host):
    r = read(profile)
    trace = read(profile + "-trace")
    v.require(trace["clock"].split()[:3] == host["clock"].split()[:3] == ["monotonic", "0", "0"],
              "different time namespaces")
    v.require(r["profile"] == profile and r["binary"] == SERVER and r["keys"] == 8192
              and r["interval"] == 10 and r["cycles"] == 24 and v.check_atomic(r), "fixture differs")
    v.require(v.check_runtime(r, profile)[0] == "debian", "runtime differs")
    limit = v.EXPECTED_MEMORY_MIB[profile]
    v.require(r["memory_mib"] == limit, "memory limit")
    for phase in ("load", "restart"):
        v.check_cgroup(r[phase]["cgroup"], limit, phase)
    before, after = (v.check_verification(r[k]["result"], 8192, k) for k in ("load", "restart"))
    v.require(before == after, "restart mismatch")
    load = r["load"]["result"]
    workers = load["workers"]
    reads, writes, busy = v.check_workers(workers, profile)
    v.workload_summary(workers, 8192, before[2], load["elapsed_seconds"])
    v.check_reclaims(load["reclaims"], profile, 24, profile)
    v.require(load["elapsed_seconds"] >= 240 + sum(x["seconds"] for x in load["reclaims"]), "short")
    if profile == "economy":
        v.require(r["admission_wait_ms"] == r["reclaim_wait_ms"] == 250, "wait settings")
        v.check_admission(load, profile, 250)
    v.check_timeline(load)
    begin = trace["start_ns"]
    end = begin + round(load["elapsed_seconds"] * 1e9)
    v.require(host["samples"][0][0] <= begin < end <= host["samples"][-1][0], "probe coverage")
    slow = []
    v.require(trace["slow"].keys() == workers.keys(), "missing lane")
    for lane, samples in trace["slow"].items():
        last = begin
        for t, duration, op in samples:
            v.require(last <= t < t + duration <= end and duration >= 50 * MS
                      and op in workers[lane], "bad event")
            last = t + duration
            slow.append((t, last, lane, op))
        for op, (offset, duration) in load["timeline_ns"]["maxima"][lane].items():
            matches = [(d, -t) for t, d, action in samples if action == op]
            v.require(len(matches) <= workers[lane][op]["count"], "too many events")
            if duration >= 50 * MS:
                v.require(matches and max(matches) == (duration, -begin-offset), "maximum lost")
            else:
                v.require(not matches, "unexpected event")
    print(profile, "completed", reads+writes, "busy", busy, "slow busy", sum(s[3]=="busy" for s in slow))
    reclaims = [(begin+t, begin+t+d) for t, d in load["timeline_ns"]["reclaims"]]
    return [s for s in slow if s[3] != "busy"], reclaims


def main():
    host = read("host")
    fsync = []
    last = 0
    for start, write, attr, sync in host["samples"]:
        v.require(start > last and min(write, attr, sync) > 0, "bad control interval")
        last = start + write + attr + sync
        if sync >= 20 * MS:
            fsync.append((last-sync, last))
    gaps = [(start, start+d) for start, d in host["gaps"]]
    print("control count", len(host["samples"]), "fsync >=20ms", len(fsync),
          "maximum phase ms", [round(max(col)/MS, 3) for col in list(zip(*host["samples"]))[1:]])
    print("sleep intervals >=20ms", len(gaps), "max ms", max((b-a for a,b in gaps), default=0)/MS)
    ordinary, _ = check("ordinary", host)
    economy, reclaim = check("economy", host)
    print("economy lanes with >=10ms overlap per reclaim",
          [len({s[2] for s in economy if overlap(s, [window]) >= 10*MS}) for window in reclaim])
    for profile, calls, peers in (("ordinary", ordinary, economy), ("economy", economy, ordinary)):
        print(profile, "successful >=50ms", len(calls), ">=250ms", sum(b-a >= 250*MS for a,b,*_ in calls))
        print("overlap >=10ms with fsync, peer, reclaim, sleep",
              [sum(overlap(s, group) >= 10*MS for s in calls) for group in (fsync, peers, reclaim, gaps)])
        for s in sorted(calls, key=lambda x: x[0]-x[1])[:6]:
            print(*s[2:], round((s[1]-s[0])/MS, 3),
                  [round(overlap(s, group)/MS, 3) for group in (fsync, peers, reclaim, gaps)])


if __name__ == "__main__":
    main()
