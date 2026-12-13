# Economy point writes with a shared encoding buffer

**Decision: keep the existing engine.** On ext4 with four writers and
64 KiB values, median trial p99 went from 4.437 to 4.640 ms in the
initial sweep. In the [longer follow-up](repeat.md) it went from 3.600
to 4.171 ms (+15.9%), above the 10% regression limit used in the
[earlier group experiment](../2026-12-13-tls-gather/). Eight of ten
pairs got slower at p99. Median throughput fell 2.1%. The test does
not isolate which part of the change caused the difference. A follow-up
should separate admission and key storage from record encoding.

On tmpfs with one writer and 64-byte values, throughput rose from
86,057 to 111,011 keys/s and CPU per key fell from 14.16 to 11.50 µs.
All six pairs agreed on both measures. In the same cell on disk the
medians were 996 and 1,046 keys/s, with only four throughput wins.
For four writers on disk the small-value median rose 2% but the change
won only two throughput pairs. Peak process memory did not consistently
decrease. These results support reducing CPU work on the hot path.
They do not establish a general improvement in durable throughput.

All 260,096 insertions across both builds matched after clean reopen.
The candidate passed 425 macOS checkpoint store tests plus a separate
new grouped record test, and ten Linux tests including queue ordering,
SIGKILL, quota refusal and log and witness failure injection. The new
test compares the exact log against separately encoded records and checks
overlay key accounting for repeated puts and deletes. Reproduce with
`cargo test --locked --lib -- checkpoint_store::commit::group:: checkpoint_store::tests::group_commit_faults`.
These results do not qualify the change for deployment.

## Experimental patch

The leader used to encode each admitted record in a separate vector
before copying it into the group's reserved buffer. It now appends
straight to that buffer using the same header and record CRC functions.
This removes one allocation and one copy of 17 header bytes, the key,
the value and 4 checksum bytes per encoded record. Queued values are
still owned copies. The admission map and the published overlay can
share the request's key allocation. The last-write map already tracks
deletions, so it also tells us when a distinct overlay slot was charged.
A solo write needs neither a distinct-key set nor a last-write allocation.

The byte limit, per-write admission, on-disk record boundaries, checksums,
deadline check, full synchronization and publication order are unchanged.
This does not combine independent operations into an atomic batch.

## Reproduction

Use a disposable Linux checkout at 8a1144d4. Build the baseline before
applying the archived candidate patch. Copy candidate.patch.gz,
build.sh, run.py and review.py to the checkout root. The Atlas build used Docker
rust:1-bookworm (image ID
75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94).
The large example is generated from durable_kv_write_bench by changing
only the 64-byte value array length to 65,536 bytes.

```sh
set -eu
sh build.sh base
gzip -dc candidate.patch.gz | git apply
sh build.sh new
python3 run.py > runs.jsonl
gzip -n runs.jsonl
python3 -B review.py
python3 run.py --repeat > repeat.jsonl
gzip -n repeat.jsonl
python3 -B review.py --repeat
```

Executable digests are in [binaries.sha256](binaries.sha256).
The [table](table.md) shows baseline → candidate. Parentheses count
strict wins in six adjacent pairs, higher for throughput and lower for
the other metrics. Each process uses fresh storage. Pair order alternates
and workloads rotate. Each lane inserts disjoint 8-byte keys using
the embedded economy-point path with a fresh deadline per request.
The main sweep uses 8,192 small keys on RAM, 1,024 small keys on disk
and 384 large values on each medium. The large disk repeat uses 1,024.
Each run drops the store, reopens and checks the entire ordered state.
Throughput includes streaming fixture generation. Latencies measure
individual calls. CPU covers the entire process including generation,
open, maintenance and verification. Peak is process VmHWM before reopen.
Commits count group synchronizations and fallback single commits.

Disk uses ext4 under /var/tmp on Atlas x86-64. RAM uses /dev/shm to
expose costs without waiting for physical storage and provides no
power-loss durability. Neither run imposes a memory limit or includes
TLS, quotas under pressure, deletes or sustained database growth.
