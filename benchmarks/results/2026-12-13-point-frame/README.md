# Direct encoding of single-key TLS replies

The server now encodes a present value directly into the final framed
buffer. This removes the intermediate hex string, its UTF-8 and hex
validation passes and a copy of twice the value length. Empty values
remain empty strings and absent keys remain JSON null. The storage read
limit, response length check and deadline check still apply.

Medians over 12 processes per arm, in microseconds per GET. CPU includes
server user and system time. Latency includes the local Python SDK.
The final column counts pairs with lower server CPU per GET.

| Profile | Bytes | CPU before → after | p50 before → after | p99 before → after | CPU wins |
|---|---:|---:|---:|---:|---:|
| Ordinary | 64 | 6.79 → 6.86 | 21.06 → 20.75 | 47.42 → 44.62 | 9/12 |
| Economy | 64 | 6.73 → 6.85 | 20.50 → 21.10 | 41.56 → 45.25 | 5/12 |
| Ordinary | 4096 | 9.68 → 8.79 | 29.87 → 28.06 | 57.44 → 49.94 | 10/12 |
| Economy | 4096 | 9.50 → 8.74 | 29.65 → 28.52 | 59.67 → 49.33 | 12/12 |
| Ordinary | 65536 | 41.71 → 35.60 | 160.13 → 154.27 | 264.44 → 250.29 | 12/12 |
| Economy | 65536 | 41.84 → 36.02 | 161.35 → 155.24 | 242.06 → 239.73 | 12/12 |

All 184,320 timed reads matched. At 64 KiB, median CPU per GET fell
14–15% and p50 latency fell about 4% in both profiles. At 64 bytes
there is no consistent improvement. Economy p99 at 64 bytes rose 8.9%
by median, with five of twelve pairs improving. Tail comparisons varied
across runs on this shared Mac. This checks a warm set of eight keys
per size with a single persistent TLS client. It cannot establish Linux
throughput, resident memory, cold reads or concurrent write performance.

## Reproduction

Build both revisions with `cargo build --release --locked --features server,packed-sql --bin emda-server`.
The baseline was built from 2ba662ff with identical server sources to
7008c128. The candidate uses the changes in this commit. Use the same
Python SDK and the updated driver for both. The three raw reports record
binary and SDK hashes, platform and TLS versions. Each runs four pairs,
alternating build order and reversing profile order halfway through.
The CPU sample excludes writes and preflight reads.

```sh
for suffix in '' 2 3; do
  python3.15 -B -m scripts.benchmarks.kv_wire_ab "$BEFORE" "$AFTER" > "point-wire$suffix.json"
done
```

Run `python3 summarize.py` beside the macOS reports to print CPU, p50
and p99 medians, relative differences and pair counts.

## Linux repeat under concurrent load

On AtlasServer the [baseline package](../2026-12-13-package-recovery/README.md)
and a release build of 2f63683d were compared over 12 additional pairs.
All 184,320 timed reads matched. Client and server shared a two-CPU,
256 MiB container with swap disabled. The host also ran both mixed
endurance tests. This comparison has no Linux process CPU samples.

| Profile | Bytes | p50 µs before → after | p99 µs before → after | p99 wins |
|---|---:|---:|---:|---:|
| Ordinary | 64 | 134.04 → 134.30 | 392.87 → 364.66 | 7/12 |
| Economy | 64 | 127.12 → 131.55 | 383.95 → 389.38 | 5/12 |
| Ordinary | 4096 | 176.47 → 175.67 | 445.01 → 463.14 | 4/12 |
| Economy | 4096 | 169.98 → 176.19 | 369.07 → 411.25 | 5/12 |
| Ordinary | 65536 | 832.01 → 794.83 | 1496.85 → 1403.94 | 8/12 |
| Economy | 65536 | 832.77 → 798.45 | 1572.73 → 1339.41 | 9/12 |

Both profiles had lower 64 KiB p50 in nine pairs. Small-value results
were mixed. In particular, economy 4 KiB p99 rose 11.4% by median.
Repeat without concurrent endurance traffic before attributing that
difference to the encoding change.

To reproduce, use a private disposable Linux directory with the exact
baseline under `package/`, an export of 2f63683d under `point/`, the
populated Cargo home under `cargo/` and both pinned images available.
Run `sh run-linux.sh` from that directory. The script builds offline
and writes to `target/` and three JSON files in the working directory.
Run `python3 summarize.py --linux` beside those reports.
