"""Validate both recorded series and compare by executable digest."""
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
from statistics import median

OLD = "b58b2c5839adad0f97d2785512d8bcc87818180d904ebda26dce8dcc08f7ac57"
NEW = "4501e9f7a9c1d74a104f858d9d8abfce3c90d88435e0edfc26c89991661742f2"
DEFERRED = "0521ea27463379cc89180d163c2d4cfcaa446e86c7553348500ea6dd1f712705"
SUCCESS = "54f0849ccc6bda011fd190fe1d47edba8b9f444f7e466a917ac6c3302763c201"
ADAPTIVE = "df160633d68a7ddb8875e6143ef8593625f4d9de73288abd0c74cecb22db8dba"
FILTERED = "b1c3cfad729de0e617578b3500ebed664c55bf83d0b3ef631c40b40935432043"
N = 3072
SCOPES = {
    "operator": (N, 0, 0), "red": (N//2, N//2, 0),
    "blue": (N//2, N//2, 0), "denied": (0, 0, N),
}


def check(valid):
    if not valid:
        raise ValueError("inconsistent SQL load evidence")


def collect(filename, first, second):
    data = json.loads(Path(__file__).parent.joinpath(filename).read_text())
    check(data["binaries"] == {"baseline": first, "candidate": second})
    check((data["cycles"], data["requests"], data["warmup"]) == (6, N, 48))
    check([t["arm"] for t in data["trials"]] == ["baseline", "candidate", "candidate", "baseline"] * 6)
    series = defaultdict(list)
    counts = Counter()
    for trial in data["trials"]:
        digest = data["binaries"][trial["arm"]]
        check(set(trial["profiles"]) == {"ordinary", "economy"})
        for profile, cases in trial["profiles"].items():
            check(set(cases) == {"two", "three", "mixed"})
            for case, result in cases.items():
                lanes = result["lanes"]
                expected = list(SCOPES) if case == "mixed" else ["operator"] * 4
                check([lane["credential"] for lane in lanes] == expected)
                for lane in lanes:
                    observed = {k: lane[k] for k in ("visible", "hidden", "forbidden")}
                    check(tuple(observed.values()) == SCOPES[lane["credential"]])
                    counts.update(observed)
                    check(0 < lane["p50_us"] <= lane["p99_us"] <= lane["max_us"] < math.inf)
                readers = [lane for lane in lanes if lane["credential"] != "denied"]
                rate, cpu = result["reads_per_second"], result["server_cpu_ns"]
                check(0 < cpu < math.inf and 0 < result["seconds"] < math.inf)
                check(math.isclose(rate * result["seconds"], N * len(readers)))
                series[profile, case, digest].append(
                    (rate, cpu / (4 * N * 1000), max(l["p99_us"] for l in readers)))
    print(filename, counts)
    return series


def report(old, new, *sources):
    print("profile case | reads/s | CPU us/attempt | worst reader p99 us")
    for profile in ("ordinary", "economy"):
        for case in ("two", "three", "mixed"):
            print(profile, case, end=" ")
            for col in range(3):
                a, b = [[v[col] for s in sources for v in s[profile, case, arm]]
                        for arm in (old, new)]
                x, y = median(a), median(b)
                wins = sum(j > i if col == 0 else j < i for i, j in zip(a, b))
                print(f"| {x:.2f} {y:.2f} {100*(y/x-1):+.2f}% {wins}/{len(a)}", end=" ")
            print()


if __name__ == "__main__":
    for prefix, old, new in (("", OLD, NEW), ("deferred/", NEW, DEFERRED),
                             ("success/", DEFERRED, SUCCESS),
                             ("success/probe/timing/", SUCCESS, ADAPTIVE),
                             ("filtered/", SUCCESS, FILTERED)):
        forward = collect(prefix + "forward.json", old, new)
        reverse = collect(prefix + "reverse.json", new, old)
        report(old, new, forward)
        report(old, new, reverse)
        report(old, new, forward, reverse)
