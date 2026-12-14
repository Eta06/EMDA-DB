"""Review the local CPU screen and the paired TLS runs."""
import gzip
import json
from pathlib import Path
from statistics import mean, median


def check(condition, description):
    if not condition:
        raise ValueError(description)


def review():
    screen = json.loads(Path("mac.json").read_text())
    print("Bytes | CPU µs A/B | traced peak bytes A/B")
    for row in screen["results"]:
        times = row["us"]
        check(all(len(times[arm]) == 10 for arm in "AB"), "missing CPU samples")
        a, b = (median(times[arm]) for arm in "AB")
        print(f"{row['size']} | {a:.2f}/{b:.2f} | {row['peak']['A']}/{row['peak']['B']}")

    rows = [json.loads(line) for line in Path("tls.jsonl").read_text().splitlines()]
    check(len({row["binary"] for row in rows}) == 1, "server changed")
    cases = [(64, 512), (1024, 512), (16384, 256), (65536, 160)]
    profiles = ("ordinary", "economy")
    expected = [(pair, arm, profile, size, count)
                for pair in range(8) for arm in ("BA" if pair % 2 else "AB")
                for profile in profiles for size, count in cases]
    check([(r["pair"], r["label"], r["profile"], r["size"], r["count"])
           for r in rows] == expected, "incomplete or reordered TLS trials")
    print("Timed PUTs", sum(r["count"] for r in rows), "warmups", 16 * len(rows))
    print("Profile | Bytes | driver CPU µs A/B | B CPU wins | PUT/s A/B | p50 ms A/B | p99 ms A/B")
    for profile in profiles:
        for size, count in cases:
            a, b = ([r for r in rows if r["profile"] == profile and
                     r["size"] == size and r["label"] == arm] for arm in "AB")
            wins = sum(y["driver_cpu_ns"] < x["driver_cpu_ns"] for x, y in zip(a, b, strict=True))

            def both(fn, digits=2):
                return "/".join(f"{median(map(fn, group)):.{digits}f}" for group in (a, b))

            print(profile, size, both(lambda r: r["driver_cpu_ns"] / (1000 * count)),
                  wins, both(lambda r: count * 1e9 / r["wall_ns"], 1),
                  both(lambda r: r["p50_ns"] / 1e6), both(lambda r: r["p99_ns"] / 1e6),
                  sep=" | ")


    with gzip.open("paired.json.gz", "rt") as stream:
        paired = json.load(stream)
    check(paired["binary"] == rows[0]["binary"], "different paired server")
    expected = [[profile, size, i, arm] for profile in profiles for size, _ in cases
                for i in range(512) for arm in ("AB" if i % 2 == 0 else "BA")]
    check([r[:4] for r in paired["rows"]] == expected, "paired order mismatch")
    print("Interleaved profile | Bytes | mean CPU µs A/B | p50 ms A/B | p99 ms A/B")
    for profile in profiles:
        for size, _ in cases:
            metrics = []
            for arm in "AB":
                group = [r for r in paired["rows"] if r[:2] == [profile, size] and r[3] == arm]
                wall = sorted(r[5] / 1e6 for r in group)
                metrics.append([mean(r[4] for r in group) / 1000, median(wall), wall[506]])
            print(profile, size, *(f"{x:.2f}/{y:.2f}" for x, y in zip(*metrics)), sep=" | ")


if __name__ == "__main__":
    review()
