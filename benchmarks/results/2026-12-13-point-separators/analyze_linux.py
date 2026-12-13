"""Check the 64 MiB Linux runs, including cross-build recovery."""
import json
from pathlib import Path
from statistics import median

rows = [json.loads(line) for line in Path(__file__).with_name("linux.jsonl").read_text().splitlines()]
order = ["base", "new", "new", "base"]
scan_hash = "00b24bcb45cd154b76d0e3a763444996ac05a1591955f3933442cb0338d6afbc"
expected = [("base", "prepare"), ("base", "reclaim")]
expected.extend((a, p) for a in order for p in ("scan", "read-stream"))
for a in order:
    expected.extend([("base", "prepare"), ("base", "reclaim"), (a, "maint"),
                     (a, "verify-maint"), (a, "reclaim"), (a, "verify-maint"),
                     ("new" if a == "base" else "base", "verify-maint")])
if [(r["arm"], r["phase"]) for r in rows] != expected:
    raise ValueError("incomplete or out-of-order trials")

def check(fields, **wanted):
    if not wanted.items() <= fields.items():
        raise ValueError((fields, wanted))

def parse(line):
    return dict(item.split("=", 1) for item in line.split())

builds = {}
for i, row in enumerate(rows):
    arm, phase = expected[i]
    if builds.setdefault(arm, row["sha256"]) != row["sha256"]:
        raise ValueError("build changed")
    result = row.get("result", row)
    check(result["events"], oom=0, oom_kill=0, oom_group_kill=0)
    limit = 768 if i < 2 else 64
    peak = result["peak_bytes"] if "result" in row else row["peak"]
    if not 0 < peak <= limit << 20:
        raise ValueError("memory limit")
    if phase == "read-stream":
        check(result, engine="economy-point", limit_mib=64, keys=1000000, page_size=4096)
        if not result["before_pages"] or any(f["resident"] for f in result["before_pages"].values()):
            raise ValueError("eviction")
        if [(p["pass"], p["verified"]) for p in result["passes"]] != [("warmup", 60000), ("continued", 60000)]:
            raise ValueError("incomplete point reads")
        for p in result["passes"]:
            check(parse(p["cache"]), blocks="47363", effective_block_bytes="4096", cache_hits="0")
    elif phase == "scan":
        check(result["result"], phase="scan", engine="economy-point", scanned="1000000",
              sha256=scan_hash, blocks="47363", effective_block_bytes="4096")
    else:
        check(row, limit_mib=limit)
        fields = parse(row["output"])
        check(fields, engine="economy-point", phase="verify" if phase == "verify-maint" else phase)
        if phase == "maint":
            check(fields, keys="100000", ops="40000")
        elif phase == "verify-maint":
            check(fields, keys="100000", present="116000", deleted="4000", result="exact")
        elif phase == "reclaim":
            check(fields, live_keys="1000000" if i == 1 else ("100000" if (i-10)%7 == 1 else "116000"))
        else:
            check(fields, keys="1000000" if i == 0 else "100000")

if len(set(builds.values())) != 2:
    raise ValueError("expected two builds")
print(builds)
for arm in ("base", "new"):
    def trials(phase):
        return [r for r in rows if r["arm"] == arm and r["phase"] == phase]
    scans = [r["result"]["result"] for r in trials("scan")]
    passes = [r["result"]["passes"][1] for r in trials("read-stream")]
    writes = [parse(r["output"]) for r in trials("maint")]
    print(arm, "directory KiB", median(int(r["directory_kib"]) for r in scans))
    print("scan seconds", [r["seconds"] for r in scans])
    for k in ("ops_s", "p99_us", "read_bytes"):
        print(k, [p[k] for p in passes])
    print("anonymous KiB", [p["memory"]["anonymous_kib"] for p in passes])
    print("write ops/s", [r["ops_per_s"] for r in writes])
    print("write peak MiB", [round(r["peak"]/1048576, 2) for r in trials("maint")])
    print("write p99 us", [r["p99_us"] for r in writes])
    print("write maximum us", [r["max_us"] for r in writes])
