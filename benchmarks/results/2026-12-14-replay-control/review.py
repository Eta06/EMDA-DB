"""Validate the complete crossover, then compare per-process and paired statistics."""
import gzip
import hashlib
import json
from pathlib import Path
from statistics import median


def require(ok, message):
    if not ok:
        raise ValueError(message)


def metrics(row, size, arm):
    publish = 1017 if size == 4096 else 1024
    slots = 1 + (publish - 1)*16
    require((row["profile"], row["width"], row["verified"], row["requests"]) ==
            ("economy", 16, 16384, 1024), "shape or verification count")
    require(row["slots"] == slots and row["hits"] == (slots-2 if arm == "B" else 0),
            "unexpected replay path")
    times = row["commit_ns"]
    require(len(times) == 1024 and min(times) > 0 and sum(times) <= row["wall_ns"], "timing")
    wait = times[publish-1]
    require(0 < row["replay_ns"] <= wait and 0 < row["publish_cpu"] <= row["cpu_ns"], "phase")
    cg = row["cgroup"]
    require(cg["oom"] == cg["oom_kill"] == 0 and min(cg.values()) >= 0, "resource counters")
    prior = sorted(times[:publish-1])
    return dict(replay_ms=row["replay_ns"]/1e6, publish_ms=wait/1e6,
                publish_cpu_ms=row["publish_cpu"]/1e6,
                other_cpu_ms=(row["cpu_ns"]-row["publish_cpu"])/1e6,
                pre_p99_us=prior[(99*len(prior)-1)//100]/1000,
                p99_us=sorted(times)[-11]/1000, peak_ms=max(times)/1e6,
                keys_s=16384e9/row["wall_ns"], rss_MiB=row["server_peak_kib"]/1024,
                mem_stall_ms=cg["memory_stall_us"]/1000, cpu_stall_ms=cg["cpu_stall_us"]/1000,
                io_stall_ms=cg["io_stall_us"]/1000, max_events=cg["max"])


def digest(data):
    return hashlib.sha256(data).hexdigest()


def series(folder, reverse):
    required = {"inputs.sha256", "pressure.txt", "rows.jsonl.gz"}
    for line in (folder / "SHA256SUMS").read_text().splitlines():
        sha, name = line.split()
        require(name in required, "unexpected file")
        required.remove(name)
        require(digest((folder / name).read_bytes()) == sha, name)
    require(not required, "incomplete manifest")
    with gzip.open(folder / "rows.jsonl.gz", "rt") as f:
        meta = json.loads(next(f))
        rows = [json.loads(line) for line in f]
    hashes = {name: sha for sha, name in (line.split() for line in (folder / "inputs.sha256").read_text().splitlines())}
    require(meta["server"] == hashes["target/release/emda-server"] and
            meta["sdk"] == hashes["sdk/python/emda_db.py"] and meta["cpus"] == [2,3], "inputs")
    driver = Path("replay.py").read_bytes()
    if reverse:
        driver = driver.replace(b'("AB" if pair % 4 in (0, 3) else "BA")',
                                b'("BA" if pair % 4 in (0, 3) else "AB")')
    require(hashes["replay.py"] == digest(driver), "driver")
    require(hashes["run.sh"] == digest(Path("run.sh").read_bytes()), "container settings")
    schedule = [(size, i, arm) for size, n in [(4096,12),(64,8)] for i in range(n)
                for arm in ("AB" if (i%4 in (0,3)) != reverse else "BA")]
    require(len(rows) == len(schedule), "missing or extra trials")
    for (size, i, arm), row in zip(schedule, rows):
        require((row["bytes_per_value"], row["pair"], row["arm"]) == (size,i,arm), "order")
        metrics(row, size, arm)
    return meta, rows


def report(rows):
    for size in (4096,64):
        a,b = [[metrics(r,size,arm) for r in rows if r["arm"] == arm and r["bytes_per_value"] == size]
               for arm in "AB"]
        print(size, "bytes | medians A B | median paired change (%) | B lower")
        for field in a[0]:
            pairs = [(x[field], y[field]) for x,y in zip(a,b)]
            delta = round(median(100*(y/x-1) for x,y in pairs),2) if all(x for x,y in pairs) else "n/a"
            print(field, *(round(median(v),3) for v in zip(*pairs)), delta, sum(y<x for x,y in pairs))


if __name__ == "__main__":
    meta, first = series(Path("forward"), False)
    other, second = series(Path("reverse"), True)
    require(meta == other, "environment or binaries changed")
    print(meta)
    for title, rows in [("forward", first), ("reverse", second), ("combined", first+second)]:
        print(title)
        report(rows)
