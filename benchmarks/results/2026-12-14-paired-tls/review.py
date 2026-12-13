"""Recompute medians from the archived Linux paired TLS run."""
import json
from pathlib import Path
from statistics import median

def check(condition, detail):
    if not condition:
        raise ValueError(detail)


def review(doc, repeat=False, isolate=False):
    requests = 1024 if repeat else 256
    count = 16 * requests
    digests = dict(line.split()[::-1] for line in Path("SHA256SUMS").read_text().splitlines())
    check(doc["servers"] == {"A": digests["baseline"], "B": digests["target/release/emda-server"]}, "binary drift")
    check(doc["sdk_sha256"] == {"A": digests["old/sdk/python/emda_db.py"], "B": digests["sdk/python/emda_db.py"]}, "SDK drift")
    for hashes in (doc["servers"], doc["sdk_sha256"]):
        check(len(set(hashes.values())) == 2, "duplicate arms")
    profiles = ["ordinary", "economy"]
    sequence = [(size, pair, profile, arm)
                for size in (4096, 64) for pair in range(12)
                for profile in (profiles if pair % 2 == 0 else profiles[::-1])
                if not repeat or (size == 64) == (profile == "ordinary")
                for arm in ("AB" if (pair % 4 in (0, 3)) != repeat else "BA")]
    if isolate:
        sequence = [(4096, i, "economy", arm)
                    for i, order in enumerate(("ACBD", "CDAB", "DBCA", "BADC") * 2)
                    for arm in order]
    trials = {}
    for key, row in zip(sequence, doc["results"], strict=True):
        check(key == tuple(row[k] for k in ("bytes_per_value", "pair", "profile", "arm")), key)
        if isolate:
            check((row["server"], row["sdk"]) == tuple(dict(A="AA", B="BB", C="AB", D="BA")[key[3]]), key)
        check((row["verified"], row["requests"], row["width"]) == (count, requests, 16), key)
        timings = sorted(row["commit_ns"])
        check(len(timings) == requests and all(type(x) is int and x > 0 for x in timings), key)
        check(sum(timings) <= row["wall_ns"], key)
        check(row["keys_s"] == round(count*1e9 / row["wall_ns"], 1), key)
        check(row["request_p50_us"] == timings[(requests-1)//2]/1000 and row["request_p99_us"] == timings[(99*requests-1)//100]/1000
              and row["request_max_us"] == timings[-1]/1000, key)
        check(min(row[k] for k in ("cpu_ns","driver_ns","server_peak_kib")) > 0, key)
        trials[key] = (row["cpu_ns"]/(requests*1000), row["driver_ns"]/(requests*1000),
                       (row["cpu_ns"]+row["driver_ns"])/(requests*1000), row["keys_s"],
                       row["request_p50_us"], row["request_p99_us"], row["server_peak_kib"]/1024)
    if isolate:
        for j, label in enumerate(("server","driver","combined","keys/s","p50","p99","MiB")):
            samples = {arm: [trials[4096, i, "economy", arm][j] for i in range(8)] for arm in "ABCD"}
            print(label, *[f"{median(series):.2f}" for series in samples.values()])
            for name, pairs in (("server", ("AD","CB")), ("SDK", ("AC","DB")), ("both", ("AB",))):
                ratios = [y/x for a,b in pairs for x,y in zip(samples[a], samples[b])]
                wins = sum(v>1 if j==3 else v<1 for v in ratios)
                print(name, f"{100*(median(ratios)-1):+.1f}% {wins}/{len(ratios)}")
        return
    for profile in profiles:
        for size in (4096,64):
            if (size, 0, profile, "A") not in trials:
                continue
            print(profile, size, "A B delta% B wins")
            for j, label in enumerate(("server","driver","combined","keys/s","p50","p99","MiB")):
                samples = [[trials[size, i, profile, arm][j] for i in range(12)] for arm in "AB"]
                a,b = map(median,samples)
                wins = sum(y>x if j==3 else y<x for x,y in zip(*samples))
                print(label, f"{a:.2f} {b:.2f} {100*(b/a-1):+.1f} {wins}/12")


if __name__ == "__main__":
    review(json.loads(Path("results.json").read_text()))
    print("Longer repeat")
    review(json.loads(Path("repeat.json").read_text()), repeat=True)
    print("Crossed arms A B C D")
    review(json.loads(Path("isolate.json").read_text()), repeat=True, isolate=True)
