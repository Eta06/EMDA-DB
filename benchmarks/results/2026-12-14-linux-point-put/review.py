"""Check the Linux follow-up against its pinned executable and SDK inputs."""
import gzip
import json
from pathlib import Path
from statistics import mean, median
import subprocess
import sys

HERE = Path(__file__).resolve().parent
SERVER = "57b2cbc3d38586a4caeef30dfd532b4e8ff9013b5cfc74e3a2c957f80fbdd5b4"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def main():
    original = json.loads((HERE.parent / "2026-12-14-python-point-put/mac.json").read_bytes())
    screen = json.loads((HERE / "encode.json").read_bytes())
    require(screen["sdk"] == original["sdk"], "unexpected SDK input")
    require(screen["arch"] == "aarch64", "unexpected architecture")
    print("Bytes | CPU µs A/B | peak bytes A/B")
    for row, reference in zip(screen["results"], original["results"], strict=True):
        for field in ("size", "count", "hash"):
            require(row[field] == reference[field], f"frame input mismatch: {field}")
        a, b = (row["us"][k] for k in "AB")
        require(len(a) == len(b) == 10, "missing CPU samples")
        print(f"{row['size']} | {median(a):.2f}/{median(b):.2f} | {row['peak']['A']}/{row['peak']['B']}")

    trials = [read_pairs(HERE / "paired.json.gz")]
    trials.extend(read_pairs(HERE / "repeats" / f"{n}.json.gz") for n in range(2, 7))
    print("Profile | Bytes | CPU µs A/B | p50 ms A/B | p99 ms A/B | CPU/p50/p99 wins")
    for key in trials[0]:
        a, b = zip(*(trial[key] for trial in trials))
        columns = []
        wins = []
        for x, y in zip(zip(*a), zip(*b)):
            columns.append(f"{median(x):.3f}/{median(y):.3f}")
            wins.append(str(sum(after < before for before, after in zip(x, y))))
        print(*key, *columns, "/".join(wins), sep=" | ")

    control = HERE / "control.jsonl.gz"
    with gzip.open(control, "rt") as stream:
        for line in stream:
            run = json.loads(line)
            require(run["binary"] == SERVER, "unexpected control server")
            require(all(run["sdk"][k] == screen["sdk"][k] for k in "AB"), "unexpected control SDK")
    reviewer = HERE.parent / "2026-12-14-python-put-control/review.py"
    sys.stdout.flush()
    subprocess.run([sys.executable, "-B", reviewer, control], check=True)


def read_pairs(path):
    with gzip.open(path, "rt") as stream:
        paired = json.load(stream)
    require(paired["binary"] == SERVER, "unexpected interleaved server")
    rows = iter(paired["rows"])
    result = {}
    for profile in ("ordinary", "economy"):
        for size in (64, 1024, 16384, 65536):
            samples = {"A": [], "B": []}
            for i in range(512):
                for arm in ("AB" if i % 2 == 0 else "BA"):
                    row = next(rows, None)
                    require(row and row[:4] == [profile, size, i, arm], "unexpected pair order")
                    cpu, wall = row[4:]
                    require(type(cpu) is type(wall) is int and cpu >= 0 and wall > 0, "timer error")
                    samples[arm].append((cpu, wall))
            metrics = []
            for arm in "AB":
                cpu, wall = zip(*samples[arm])
                metrics.append((mean(cpu) / 1000, median(wall) / 1e6, sorted(wall)[506] / 1e6))
            result[profile, size] = metrics
    require(next(rows, None) is None, "extra pair")
    return result


if __name__ == "__main__":
    main()
