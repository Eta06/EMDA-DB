"""Verify the read-during-publication experiment and print per-pair results."""
import gzip
import hashlib
import json
import os
from pathlib import Path
from statistics import median


def require(ok, message):
    if not ok:
        raise ValueError(message)


def metrics(row):
    times = row["commit_ns"]
    require(row["profile"] == "economy" and row["width"] == 16 and
            row["bytes_per_value"] == 4096 and row["verified"] == 16384, "shape")
    require(row["requests"] == len(times) == 1024 and sum(times) <= row["wall_ns"]
            and min(times) > 0, "requests")
    require(row["publications"] == [1017] and len(row["reads"]) == 1, "marker count")
    read, = row["reads"]
    cpu, = row["publish_cpu"]
    ack = times[1016]
    require(0 < read["start_ns"] < read["end_ns"] and 0 < cpu <= row["cpu_ns"], "clock")
    require(type(read["visible"]) is bool, "read visibility")
    require(row["cgroup"]["oom"] == row["cgroup"]["oom_kill"] == 0, "OOM")
    require(not any(row["stats"][k] for k in
                    ("worker_errors", "refused", "failed_groups", "capacity_rejections")), "failure")
    return dict(read_ms=(read["end_ns"] - read["start_ns"])/1e6,
                dispatch_ms=read["start_ns"]/1e6, write_ms=ack/1e6, publish_cpu_ms=cpu/1e6,
                write_p99_ms=sorted(times)[-11]/1e6, keys_s=16384e9/row["wall_ns"],
                server_cpu_ms=row["cpu_ns"]/1e6, peak_mib=row["server_peak_kib"]/1024,
                before_ack=int(read["end_ns"] < ack), saw_batch=int(read["visible"]))


def main():
    names = {"inputs.sha256", "pressure.txt", "rows.jsonl.gz"}
    for line in Path("SHA256SUMS").read_text().splitlines():
        sha, name = line.split()
        names.remove(name)
        require(hashlib.sha256(Path(name).read_bytes()).hexdigest() == sha, name)
    require(not names, "manifest")
    hashes = dict(line.split()[::-1] for line in Path("inputs.sha256").read_text().splitlines())
    for name in ("replay.py", "run.sh"):
        require(hashlib.sha256(Path(name).read_bytes()).hexdigest() == hashes[name], name)
    with gzip.open("rows.jsonl.gz", "rt") as f:
        meta = json.loads(next(f))
        rows = [json.loads(line) for line in f]
    require(meta["server"] == hashes["target/release/emda-server"] and
            meta["sdk"] == hashes["sdk/python/emda_db.py"] and meta["cpus"] == [2, 3], "inputs")
    schedule = [(i, arm) for i in range(12) for arm in ("AB" if i % 4 in (0, 3) else "BA")]
    require([(r["pair"], r["arm"]) for r in rows] == schedule, "schedule")
    a, b = [[metrics(r) for r in rows if r["arm"] == arm] for arm in "AB"]
    print("metric | median A B | median paired % | B lower")
    for key in a[0]:
        x, y = [[item[key] for item in arm] for arm in (a, b)]
        if key in ("before_ack", "saw_batch"):
            print(key, "counts", sum(x), sum(y))
            continue
        pairs = list(zip(x, y))
        print(key, round(median(x), 4), round(median(y), 4),
              round(median(100*(j/i - 1) for i, j in pairs), 2), sum(j < i for i, j in pairs))


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent)
    main()
