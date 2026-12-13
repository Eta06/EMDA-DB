# Atomic write CPU and tail latency over TLS

**No consistent end-to-end speedup.** Keep the two local encoding
improvements under observation. The [Python](../2026-12-14-python-hex/)
and [Rust](../2026-12-14-hex-decode/) component timings do not predict
the durable request p99. Across 176 completed trials, the client verified
1,703,936 values after clean server restart. Python 3.15.3 with OpenSSL
3.5.10 passed all 70 SDK tests on the new Linux build before the trials.

The table gives medians of 12 trials per arm. CPU is combined driver
and server µs per group. The last column counts pairs in which B had
a lower p99. Rows marked long are follow-ups on the two largest initial
p99 increases.

| Profile | Bytes | Groups | CPU A → B | Keys/s A → B | p99 µs A → B | B lower |
|---|---:|---:|---:|---:|---:|---:|
| Ordinary | 64 | 256 | 388 → 370 | 12,873 → 13,212 | 1,808 → 2,157 | 5/12 |
| Ordinary | 4096 | 256 | 998 → 984 | 8,358 → 8,427 | 3,094 → 2,835 | 7/12 |
| Economy | 64 | 256 | 391 → 396 | 12,430 → 12,635 | 2,179 → 2,008 | 8/12 |
| Economy | 4096 | 256 | 991 → 1,005 | 8,677 → 8,433 | 2,742 → 3,492 | 3/12 |
| Ordinary long | 64 | 1024 | 356 → 367 | 13,426 → 13,618 | 1,969 → 1,862 | 8/12 |
| Economy long | 4096 | 1024 | 976 → 1,001 | 8,934 → 8,420 | 2,807 → 3,172 | 3/12 |

For economy 4 KiB, B's median p99 rose 27.4% then 13.0%. In the
crossed follow-up B had lower p99 in four of eight rounds. A and B
medians were 3,442 and 2,888 µs, but the median **within-round**
B/A ratio was 1.022. Comparing servers while holding the SDK fixed,
the new server had lower p99 in 11 of 16 comparisons. The new SDK
had lower p99 in 8 of 16 comparisons with the server fixed. This
does not isolate a repeatable cause. Recheck on a quiet host with
sync timing and longer runs before making a latency claim.

## Method

A combines the Python SDK and Linux server at c4ade235. B combines both
at da82ed22. The [binary and SDK hashes](SHA256SUMS) identify each arm.
The A binary matches the [five-deployment run](../2026-12-14-atomic-cpu/).
B includes both the [Python encoder](../2026-12-14-python-hex/) and
[Rust decoder](../2026-12-14-hex-decode/) changes. The paired run measures
their combined effect and cannot isolate either implementation.

In the initial comparison, for each profile and value size, 12 pairs alternate AB and BA in blocks of
AB, BA, BA, AB. The profile starting each pair alternates. Each trial uses
a fresh project, an untimed warmup write, and 256 sequential groups of
16 new keys over one persistent connection. The driver checks TLS 1.3,
X25519MLKEM768 and TLS_AES_256_GCM_SHA384 on the original and reopened
connections. It stops the process cleanly and reads all 4,096 values back
after restart. This exercises persisted state across clean shutdown.
Process kills and power cuts are separate qualification steps.

The driver and server share two CPUs and a 512 MiB container with no
additional swap on Linux x86-64. Both use process CPU clocks bracketing
the timed loop. The combined number is the median of per-trial sums.
VmHWM is server peak RSS through the timed run, including startup. It
excludes filesystem cache outside the process. Rates exclude connection,
setup and verification. P99 is the third slowest request of each trial.
Shared host variation and short trials limit inference. These results
do not cover concurrency, cold wake, a 64 MiB cap or a signed candidate.

## Follow-ups

The initial 64 B ordinary and 4 KiB economy p99 increases prompted a
second run restricted to these two cases. It reverses the A/B order
and uses 1,024 groups per trial. The 128 MiB quota pilot returned
`limit` on the first economy deployment and stopped without a full report.
The repeat and crossed runs both use a 256 MiB project data quota,
leaving the container limit unchanged. Compare arms within each run.
The longer runs produce 16,384 keys per deployment and the p99 is
the eleventh slowest group.

The final 4 KiB economy run rotates four combinations. A and B use
matched versions. C uses the old server with the new SDK. D uses the
new server with the old SDK. Each arm appears twice at every position
over eight rounds. Each follows each other arm twice within rounds.
For isolated effects the reviewer compares within-round ratios at a
fixed peer version (A to D and C to B for the server, A to C and D
to B for the SDK). These comparisons share trials.

## Replay

In a copy of this directory run `gzip -dk *.json.gz`, then run `shasum -a 256 -c results.sha256` and
`python3 review.py` against the uncompressed results. The review checks
order, both SDK and server digests, all reported readback counts, sample
counts, percentiles and throughput.

To repeat from the repository root on Linux with the pinned Docker
images cached, use a new directory on disk. The Rust build needs network
access to download the locked dependencies. The tests run on loopback.

```sh
set -eu
e=benchmarks/results/2026-12-14-paired-tls
out=$(mktemp -d /var/tmp/emda-pair.XXXXXXXX)
git archive c4ade235 Cargo.toml Cargo.lock src examples tests/fixtures sdk/python scripts deploy/harbor | tar xf - -C "$out"
git show da82ed22:src/remote/wire_hex.rs >"$out/candidate.rs"
git show da82ed22:sdk/python/emda_db.py >"$out/candidate.py"
git show da82ed22:sdk/python/test_kv_put_many.py >"$out/sdk/python/test_kv_put_many.py"
cp "$e"/*.sh "$e"/*.py "$out/"
cd "$out"
sh build-pair.sh >build.log 2>&1
tail -4 build.log >SHA256SUMS
sha256sum -c SHA256SUMS
sh live.sh
sh run.sh >results.json
sh repeat.sh >repeat.json
sh isolate.sh >isolate.json
python3 review.py
```
