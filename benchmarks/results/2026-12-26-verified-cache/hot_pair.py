"""Run independent ABBA trials of hot_readers, checking the working set and counters."""
import argparse
import hashlib
import json
from pathlib import Path
import shlex
import statistics
import sys

from pair import ORDER, invoke


def run(binary, fixture, readers, width, count):
    output, cost = invoke([binary, fixture, str(readers), str(width), str(count)],
                          EMDA_BENCH_BLOCK_CACHE_BYTES=str(8 << 20))
    items = dict(x.split("=", 1) for x in shlex.split(output))
    items.pop("rlib")
    digest = items.pop("rlib_sha256")
    row = {k: json.loads(v) for k, v in items.items()}
    expected = dict(
        readers=readers, hot_keys=width, reads_per_reader=count, reads=readers * count,
        hits=readers * count, misses=0, cached_blocks=width,
        cache_limit_bytes=8 << 20, block_bytes=32768, sample_stride=127,
        samples=sum((count - r * 31 + 126) // 127 for r in range(readers)),
    )
    if not expected.items() <= row.items() or not (
        0 < row["cache_bytes"] <= row["cache_limit_bytes"]
        and 0 <= row["p50_us"] <= row["p99_us"]
        and row["reads_s"] > 0 and row["elapsed_s"] > 0
    ):
        raise ValueError(row)
    return dict(rlib_sha256=digest, **cost, **row)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--cycles", type=int, default=4)
    parser.add_argument("--reads", type=int, default=200000)
    args = parser.parse_args()
    if args.cycles < 1 or args.reads < 127:
        parser.error("need at least one cycle and 127 reads")
    bins = {name: getattr(args, name).resolve(strict=True) for name in set(ORDER)}
    hashes = {arm: hashlib.sha256(b.read_bytes()).hexdigest() for arm, b in bins.items()}
    for n in (1, 4):
        for width in (1, 64, 192):
            rates = {"base": [], "candidate": []}
            sizes = set()
            for trial, arm in enumerate(ORDER * args.cycles):
                row = run(bins[arm], args.fixture, n, width, args.reads)
                sizes.add(row["cache_bytes"])
                if len(sizes) != 1:
                    raise ValueError("the working set changed between trials")
                rates[arm].append(row["reads_s"])
                print(json.dumps(dict(trial=trial, build=arm, binary_sha256=hashes[arm], **row),
                                 separators=(",", ":")), flush=True)
            a, b = map(statistics.median, rates.values())
            print(f"{n}x{width} {a:.0f} -> {b:.0f} {100 * (b / a - 1):+.2f}%", file=sys.stderr)


if __name__ == "__main__":
    main()
