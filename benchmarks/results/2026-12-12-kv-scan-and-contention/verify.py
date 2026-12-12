"""Verify scan streams independently and summarize the three Pi rounds."""
import gzip
import hashlib
import json
import statistics
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def stream_hash(count):
    digest = hashlib.sha256()
    multiplier = 0x9E3779B97F4A7C15
    mask = (1 << 64) - 1
    for i in sorted(range(count), key=lambda n: n * multiplier & mask):
        digest.update(struct.pack("<Q", 16))
        digest.update(struct.pack(">QQ", i * multiplier & mask, i))
        digest.update(struct.pack("<Q", 64))
        digest.update(bytes([i % 251]) * 64)
    return digest.hexdigest()


def verify(log, count, warm=False):
    expected = stream_hash(count)
    rows = []
    for line in (ROOT / log).read_text().splitlines():
        if line.startswith("phase=scan "):
            row = dict(item.split("=", 1) for item in line.split())
            assert int(row["keys"]) == int(row["scanned"]) == count
            assert row["sha256"] == expected
            rows.append((row["engine"], row["seconds"], row["peak_mib"]))
    expected_engines = ["economy"] * 4 if warm else ["economy", "economy", "sqlite"]
    assert sorted(r[0] for r in rows) == expected_engines
    print(count, expected, rows)


def summarize(mode):
    with gzip.open(ROOT / (mode + ".jsonl.gz"), "rt") as source:
        runs = [json.loads(line) for line in source]
    assert len(runs) == 12
    for clients in (3, 16):
        for name in (("baseline", "point") if mode == "point" else ("emda", "sqlite")):
            rounds = []
            for run in runs:
                if (run["clients"], run.get("variant", run["engine"])) != (clients, name):
                    continue
                samples = sorted(v for group in run["samples_ns"] for v in group)
                assert len(samples) == run["verified_after_reopen"] == clients * 1000
                latency = [samples[len(samples) * p // 100] / 1000 for p in (50, 95, 99)]
                rounds.append([len(samples) * 1e9 / run["wall_ns"], *latency,
                               run["peak_rss_kib"] / 1024])
            assert len(rounds) == 3
            print(clients, name, [round(statistics.median(x), 2) for x in zip(*rounds)])


if __name__ == "__main__":
    summarize("default")
    summarize("pi")
    summarize("point")
    verify("scale.log", 1_000_000)
    verify("warm.log", 240_000, warm=True)
