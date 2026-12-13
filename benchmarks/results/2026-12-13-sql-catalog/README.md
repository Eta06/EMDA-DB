# SQL catalog allocation experiment

Kept e236b78f unchanged. The [trial patch](candidate.patch.gz) mapped
isolated catalog keys into a stack buffer and compared the current table
definition with cached bytes inside the transactional point visitor.
It still read the catalog on every lookup. This introduced another path
for read accounting, yet server throughput barely changed. The focused
scratch-boundary and two-backend stale-catalog tests passed.

## Economy server on macOS arm64

One Python client used loopback TLS, 512 rows, 128 warmups and 5,000 timed
reads per query schedule. Each series ran four ABBA cycles, swapping the
executables for [reverse](reverse.json) after [forward](forward.json).
All 480,000 timed responses matched. Report paths are shortened.
The table expresses changes relative to e236b78f in both directions.
The reverse report itself uses the trial patch as its denominator.

| Query cycle | Throughput forward | Throughput reverse | CPU per request forward | CPU per request reverse |
|---|---:|---:|---:|---:|
| One | +0.06% | −0.07% | −0.08% | −0.66% |
| Two | −0.02% | −0.04% | +0.05% | −0.59% |
| Three | −0.24% | −0.17% | −0.06% | −0.05% |

These short runs do not resolve the [Linux scheduling question](../2026-12-13-sql-linux).

## Embedded control

[Per-process medians and nearest-rank p99](embedded.json) cover six ABBA
cycles of sql_pk_read_bench. Each process verified 8,192 timed reads per
cell plus warmup. The example uses the ordinary SQL namespace on both
backends, so it only exercises the value comparison part of the change.
Other local tests ran concurrently. Treat these timings as exploratory.
An earlier pair had identical binary hashes and was discarded.

| Backend and row | Median p50 ns, base → trial | Median p99 ns, base → trial |
|---|---:|---:|
| Ordinary flat | 3500 → 3437.5 | 7896.5 → 8999.5 |
| Ordinary escaped | 3625 → 3687.5 | 8437.5 → 8604 |
| Checkpoint flat | 3333.5 → 3229.5 | 7458 → 7375 |
| Checkpoint escaped | 3729.5 → 3646 | 7896 → 8083.5 |

## Reproduce

Use two clean exports of e236b78f with separate target directories.
Apply the decompressed patch to the second. In each export run

```sh
cargo build --release --locked --features server,packed-sql --bin emda-server
cargo build --release --locked --example sql_pk_read_bench
```

Check that each pair of binaries has distinct SHA-256 digests. Set BASE
and TRIAL to the absolute export paths. From the baseline export run

```sh
a="$BASE/target/release/emda-server"
b="$TRIAL/target/release/emda-server"
python3.15 scripts/benchmarks/economy_sql_point.py "$a" "$b" --rows 512 --requests 5000 --cycles 4 --json-out forward.json
python3.15 scripts/benchmarks/economy_sql_point.py "$b" "$a" --rows 512 --requests 5000 --cycles 4 --json-out reverse.json
for cycle in 1 2 3 4 5 6; do
  for tree in "$BASE" "$TRIAL" "$TRIAL" "$BASE"; do
    "$tree/target/release/examples/sql_pk_read_bench" >> "$tree/points.jsonl"
  done
done
```
