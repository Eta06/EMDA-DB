"""Check completed GitHub Actions fuzz jobs against every declared target."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import tomllib

ROOT = Path(__file__).resolve().parents[1]
SHARD = re.compile(r"Recovery fuzzing / shard ([1-4])")
START = re.compile(r"Running `fuzz/target/x86_64-unknown-linux-gnu/release/(\w+) (.*)`")
DONE = re.compile(r"Done (\d+) runs in (\d+) second\(s\)")


def verify(run, log, commit, targets):
    if (not re.fullmatch("[a-f0-9]{40}", commit) or run["headSha"] != commit
            or run["workflowName"] != "Recovery fuzzing" or run["conclusion"] != "success"):
        raise ValueError("wrong source, workflow or outcome")
    jobs = run["jobs"]
    expected = {f"Recovery fuzzing / shard {i}" for i in range(1, 5)}
    if (len(jobs) != 4 or {job["name"] for job in jobs} != expected
            or any(job["conclusion"] != "success" for job in jobs)):
        raise ValueError("missing or unsuccessful shard")
    active, finished = {}, {}
    for line in log.decode().splitlines():
        job, _, body = line.partition("\t")
        if not SHARD.fullmatch(job):
            continue
        if match := START.search(body):
            name, args = match.groups()
            if (job in active or name in finished or name not in targets
                    or [a for a in args.split() if a.startswith("-max_total_time=")] != ["-max_total_time=60"]):
                raise ValueError(f"unexpected invocation: {name}")
            active[job] = name
        elif match := DONE.search(body):
            runs, seconds = map(int, match.groups())
            name = active.pop(job, None)
            if not name or name in finished or runs < 1 or seconds < 60:
                raise ValueError(f"invalid completion: {name}")
            finished[name] = dict(shard=int(job[-1]), runs=runs, seconds=seconds)
    if active or set(finished) != targets or len({row["shard"] for row in finished.values()}) != 4:
        raise ValueError("incomplete fuzz coverage")
    return dict(commit=commit, run=run["databaseId"], log_sha256=hashlib.sha256(log).hexdigest(),
                runs=sum(t["runs"] for t in finished.values()), targets=finished)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metadata", type=Path)
    parser.add_argument("log", type=Path)
    parser.add_argument("commit")
    args = parser.parse_args()
    manifest = tomllib.loads((ROOT / "fuzz/Cargo.toml").read_text())
    targets = {entry["name"] for entry in manifest["bin"]}
    result = verify(json.loads(args.metadata.read_text()), args.log.read_bytes(), args.commit, targets)
    print(json.dumps(result, sort_keys=True, indent=2))
