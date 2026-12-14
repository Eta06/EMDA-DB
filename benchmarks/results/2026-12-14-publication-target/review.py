"""Verify the paired 8/16/64 MiB publication probe before printing results."""
import gzip
import hashlib
import json
from pathlib import Path
from statistics import median


def require(ok, message):
    if not ok:
        raise ValueError(message)


def metrics(row, target):
    samples = row["commit_ns"]
    n = row["requests"]
    stride = {"A": 1016, "B": target * 1016 // 64}[row["arm"]]
    events = list(range(stride + 1, n + 1, stride))
    require(row["publications"] == events and len(row["publish_cpu"]) == len(events), "publication count")
    require((row["profile"], row["bytes_per_value"], row["width"], row["verified"]) ==
            ("economy", 4096, 16, 16*n), "workload")
    require(len(samples) == n and min(samples) > 0 and sum(samples) <= row["wall_ns"], "timings")
    require(0 < sum(row["publish_cpu"]) <= row["cpu_ns"], "CPU")
    require(row["cgroup"]["oom"] == row["cgroup"]["oom_kill"] == 0, "OOM")
    stats = row["stats"]
    require(not any(stats[k] for k in ("worker_errors", "refused", "failed_groups", "capacity_rejections")), "maintenance")
    ordered = sorted(samples)
    waits = [samples[i-1] for i in events]
    # Exclude the same request positions in both arms of each pair.
    positions = set(range(target * 1016 // 64 + 1, n + 1, target * 1016 // 64))
    require(set(events) <= positions, "unaligned publications")
    rest = sorted(t for i, t in enumerate(samples, 1) if i not in positions)
    return dict(other_p99_ms=rest[-(len(rest)//100+1)]/1e6,
                merges=stats["merges"], folds=stats["folds"],
                max_ms=ordered[-1]/1e6, p999_ms=ordered[-(n//1000+1)]/1e6,
                p95_ms=ordered[-(n//20+1)]/1e6, p99_ms=ordered[-(n//100+1)]/1e6, over_25ms=sum(t > 25_000_000 for t in samples),
                publish_total_ms=sum(waits)/1e6, publish_cpu_ms=sum(row["publish_cpu"])/1e6,
                cpu_ms=row["cpu_ns"]/1e6, keys_s=16e9*n/row["wall_ns"],
                peak_mib=row["server_peak_kib"]/1024, written_mib=row["write_bytes"]/2**20,
                disk_mib=row["disk"]/2**20, reopen_ms=row["reopen_ns"]/1e6,
                verify_ms=row["reads_ns"]/1e6)


def series(target):
    print("B target MiB", target)
    files = {"rows.jsonl.gz", "inputs.sha256", "pressure.txt"}
    for line in Path("SHA256SUMS").read_text().splitlines():
        sha, name = line.split()
        files.remove(name)
        require(hashlib.sha256(Path(name).read_bytes()).hexdigest() == sha, name)
    require(not files, "incomplete manifest")
    with gzip.open("rows.jsonl.gz", "rt") as f:
        meta = json.loads(next(f))
        rows = [json.loads(line) for line in f]
    hashes = dict(line.split()[::-1] for line in Path("inputs.sha256").read_text().splitlines())
    require(meta["server"] == hashes["target/release/emda-server"] and
            meta["sdk"] == hashes["sdk/python/emda_db.py"] and meta["cpus"] == [2, 3], "inputs")
    driver = Path("../sixteen/replay.py").read_bytes()
    require(b'if arm == "A" else "16"' in driver, "target")
    if target == 8:
        driver = driver.replace(b'if arm == "A" else "16"', b'if arm == "A" else "8"')
        driver = driver.replace(b'("AB" if pair % 4 in (0, 3) else "BA")',
                                b'("BA" if pair % 4 in (0, 3) else "AB")')
    require(hashlib.sha256(driver).hexdigest() == hashes["replay.py"], "driver")
    require(hashlib.sha256(Path("../run.sh").read_bytes()).hexdigest() == hashes["run.sh"], "settings")
    schedule = [(n, i, arm) for n, count in [(1024, 8), (3072, 4)] for i in range(count)
                for arm in ("AB" if (i % 4 in (0, 3)) == (target == 16) else "BA")]
    require([(r["requests"], r["pair"], r["arm"]) for r in rows] == schedule, "schedule")
    for n in (1024, 3072):
        a, b = [[metrics(r, target) for r in rows if r["requests"] == n and r["arm"] == arm]
                for arm in "AB"]
        print(n, "requests | median A B | paired % | B lower")
        for key in a[0]:
            pairs = [(x[key], y[key]) for x, y in zip(a, b)]
            change = median(100*(y/x-1) for x, y in pairs) if all(x for x, _ in pairs) else None
            print(key, *(round(median(v), 3) for v in zip(*pairs)),
                  round(change, 2) if change is not None else "-", sum(y < x for x, y in pairs))
    return meta


if __name__ == "__main__":
    import os
    root = Path(__file__).resolve().parent
    runs = []
    for target, directory in [(16, "sixteen"), (8, "eight")]:
        os.chdir(root / directory)
        runs.append(series(target))
    require(runs[0] == runs[1], "changed environment")
