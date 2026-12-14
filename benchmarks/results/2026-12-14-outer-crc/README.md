# Reuse large value CRCs in the outer batch checksum

Keep the CPU reduction. The long write stall remains open. Publication
CPU was lower in 17 of 24 pairs, with paired median changes of −4.77%
and −4.10% in the two orders. Publication elapsed time was lower in
only 12 pairs. Its paired change went from −4.97% to +0.66% when the
order reversed. Throughput shifted +5.22% then −3.60%. Neither elapsed
time nor throughput showed a consistent win.

All 48 clean restarts verified 786,432 values. No cgroup OOM was recorded.
The changes below are paired medians for 4 KiB values. Only keys/s favors
higher numbers.

| Metric | A median | B median | Paired change | B lower |
|---|---:|---:|---:|---:|
| Replay ms | 145.679 | 144.128 | −1.84% | 13/24 |
| Publication ms | 161.961 | 158.863 | −2.19% | 12/24 |
| Publication CPU ms | 147.432 | 136.810 | −4.10% | 17/24 |
| Other write loop server CPU ms | 654.879 | 648.456 | +0.26% | 12/24 |
| Request p99 ms | 3.673 | 3.579 | −4.75% | 12/24 |
| Keys/s | 7,173 | 7,186 | +0.98% | 11/24 |
| Server peak RSS MiB | 11.557 | 11.576 | +0.03% | 12/24 |

## Why reuse the value CRC

Publication must still detect damage to the log at replay time. Moving
verification earlier could leave an unchecked interval before publication.
This experiment keeps the same replay boundary, reads, SHA-256, nested
and enclosing CRC checks and ordering of failures.

For each eligible large complete child, the scanner already calculates
the value CRC from the bytes to verify the child and recover its value
location. Arm B combines that computed state into the outer batch CRC
as well. Everything between reused values, including headers, keys and
stored checksums, goes through the outer hasher normally. Failure to
parse a child still leaves the rest of the chunk and all following chunks
covered by the outer CRC. Arm A updates the outer hasher on the full
chunk before parsing. Both use the same scanner dispatch and value
length policy. The benchmark switch and timing output are absent from
production builds.

## Method

The Linux x86-64 server and persistent Python TLS client share CPUs 2
and 3, 64 MiB and no swap. Each fresh store receives a warmup key then
1,024 groups of 16 ordered new keys with 4 KiB values from a pool of 256.
The driver checks that the first run appears on write 1,017. The replay
timer covers the verified log walk inside that request. The publication
timer includes the whole request. Request p99 is computed per process.
A clean restart precedes byte comparison of all 16,384 timed values.

Each series has 12 pairs with opposite starting orders in the two
series. Reported changes are medians of 100 × (B/A − 1) per pair.
Column medians are independent. Most writes do not exercise replay,
so the loop throughput and p99 are controls for variability. This does
not measure cold storage, power loss or concurrent write traffic.

## Reproduction

Use the revision containing this report. The benchmark uses the prior
[CRC workload](../2026-12-14-replay-crc/) and its harness patch.

```sh
set -eu
e="$PWD/benchmarks/results/2026-12-14-outer-crc"
b="$e/../2026-12-14-replay-control"
work=$(mktemp -d /var/tmp/emda-outer.XXXXXXXX)
git archive HEAD Cargo.lock Cargo.toml src examples tests/fixtures scripts sdk/python deploy/harbor | tar xf - -C "$work"
cp "$b"/{run.sh,replay.py,review.py,reverse.sh} "$e"/{driver.sh,campaign.sh} "$e/../2026-12-14-delta-publish/build.sh" "$work/"
cd "$work"
gzip -dc "$e/../2026-12-14-replay-crc/harness.patch.gz" | git apply -
gzip -dc "$e/probe.patch.gz" | git apply -
sh campaign.sh
```

Use Bash with the pinned images cached. To review the archived results
offline, copy forward and reverse into a disposable directory alongside
run.sh, replay.py and review.py from replay-control, apply only
harness.patch.gz and run `python3 -B review.py`.

## CRC component check

The [isolated probe](cost/src/main.rs) processes about 64 MiB of
synthetic contiguous records per sample. It checks equality of the
outer CRC and a combined child/value result for each arm. It omits
parsing, chunk splits, file reads and SHA-256. The 65,536-byte case
cannot fit as a complete child in the engine's 64 KiB chunk.

Across 12 measured pairs at 4 KiB, median paired CRC time fell 40.34%
on Linux x86-64 and 32.35% on macOS arm64. Run `python3 report.py`
in cost to inspect both logs. To regenerate, use a disposable copy
of cost and run `sh run.sh >linux.log` on Linux and
`cargo run --locked --release >mac.log` on macOS.
