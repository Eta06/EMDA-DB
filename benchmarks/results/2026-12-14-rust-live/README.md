# Rust client durable PUTs through loopback TLS on macOS arm64

The [encoder improvement](../2026-12-14-rust-put/) translated into less
than 1% change in median end-to-end p50 in each cell. For 64 keys of
1 KiB the median fell by 25 µs on ordinary and 14 µs on economy against
a roughly 4 ms total. The 64-byte point p99 rose on both profiles.
Larger payload p99s fell, with substantial run-to-run variation. Four
pairs and 128 samples per launch give very limited tail evidence.
Keep the reduced encoder work and prioritize storage latency next.

Times in µs are medians across four launches per revision. Each arrow
shows `555dec1e` to `697c0693`. Wins count lower latency in adjacent
pairs. The percentiles use nearest rank within each launch.

| Profile | Keys × bytes | p50 | Wins | p99 | Wins |
|---|---:|---:|---:|---:|---:|
| ordinary | 1 × 64 | 3961.4 → 3929.1 | 3/4 | 4112.4 → 4232.4 | 1/4 |
| ordinary | 1 × 65536 | 3027.0 → 3006.2 | 4/4 | 4625.8 → 4099.8 | 3/4 |
| ordinary | 64 × 1024 | 4026.0 → 4000.9 | 4/4 | 5995.8 → 5047.2 | 3/4 |
| economy | 1 × 64 | 3959.5 → 3958.9 | 3/4 | 4523.9 → 4589.6 | 2/4 |
| economy | 1 × 65536 | 3034.2 → 3023.7 | 3/4 | 6466.9 → 4072.5 | 3/4 |
| economy | 64 × 1024 | 4016.7 → 4002.4 | 3/4 | 6485.7 → 5071.4 | 4/4 |

One Rust client used a persistent hybrid TLS session and distinct keys,
with one warmup and 128 measured requests per fresh store. The timer
includes operation construction through the server's null ACK and
excludes data generation, key preparation, connection setup and readback.
The two profiles alternate order per launch group. Sizes run in fixed
order and each profile/size uses two ABBA cycles. After each trial the
server stopped cleanly and a new server opened the store. The Python SDK
checked every value against a separately generated model, including
warmups. All 136,224 values matched across 6,144 timed requests and
48 warmups. Abrupt termination and concurrent workloads are separate
checks. No Linux latency or competitor ranking follows from this run.

Rust 1.100.0, Python 3.15, release-mode server from `697c0693` throughout.
The first line of `live.jsonl` identifies all three binaries by SHA-256.
An initial build reused one Cargo artifact across both revisions, caught
before timing. The build script touches the changed source and the runner
rejects identical binaries. A preliminary run against an older local
server stopped on an invalid_request for the first batch. All archived
trials ran from scratch with the rebuilt server.

## Reproduce at 697c0693 with these probe files

From the repository root with cached dependencies and no other load,
use an absolute path to the server built at that revision.

```sh
set -eu
d=benchmarks/results/2026-12-14-rust-live
t=$(mktemp -d)
sh "$d/build.sh" "$t"
PYTHONPATH=. python3.15 -B "$d/run.py" "$SERVER" "$t" >"$t/live.jsonl"
python3.15 "$d/review.py" "$t/live.jsonl"
```
