# Direct single-key records over persistent TLS

The control is the standalone server binary from the
[persistent TLS comparison](../2026-11-30-kv-tls-session/README.md).
The candidate sends KV puts and deletes through the Store's direct
point-record writer. The control encapsulates each of those writes
in a single-operation batch record. Both formats use the existing
durable log and witness. The candidate checks the request deadline
before queue submission and waits for the durable outcome after
submission. It accounts for live keys and log bytes through the
existing coordinator. Document transactions retain their batch format.

Both EMDA modes use one warmed hybrid TLS connection per client.
Redis 8.12.0 uses persistent authenticated TLS 1.3 with AOF
`appendfsync always`. Clients ran on CPUs 0–1, servers on CPUs 2–3,
on AtlasServer x86-64 ext4. Three rotated rounds per client count
at one, three, and sixteen clients used 1,000 distinct writes per
client, each followed by an exact read. All 27 cases verified
**180,000 exact pairs after process restart**.

Percentiles pool request samples per cell. The window and CPU/RSS
columns report medians across runs. Client CPU covers the timed
window. Server CPU brackets the run, including warmup. The EMDA
log length is the file's byte length after a successful workload
and shutdown. Redis's differently formatted storage is excluded
from that column.

The test suite included expired admission under a full queue,
capacity release, quota rejection, mixed point/batch replay,
and SDK session authorization. Build provenance and all test logs
are included in the raw archive.

## Latency, throughput, and resources

| Clients | Service | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (ms) | Window (s) | Keys/s | Client / server CPU (s) | Client / server peak RSS (MiB) | EMDA log bytes |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA batch record | 1.206 / 1.886 / 2.771 | 0.189 / 0.304 / 0.557 | 1.564 | 639 | 0.291 / 0.310 | 38.49 / 7.71 | 120,028 |
| 1 | EMDA point record | 1.285 / 2.175 / 3.531 | 0.195 / 0.332 / 0.631 | 1.597 | 626 | 0.280 / 0.300 | 38.44 / 7.79 | 94,028 |
| 1 | Redis persistent TLS | 1.423 / 2.269 / 3.524 | 0.273 / 0.471 / 0.837 | 1.748 | 572 | 0.415 / 0.280 | 40.25 / 20.48 | — |
| 3 | EMDA batch record | 2.175 / 3.297 / 4.480 | 0.239 / 0.475 / 0.818 | 2.521 | 1,190 | 1.006 / 0.820 | 38.99 / 7.99 | 360,028 |
| 3 | EMDA point record | 2.299 / 3.572 / 4.840 | 0.235 / 0.480 / 0.858 | 2.805 | 1,069 | 1.000 / 0.900 | 38.94 / 7.98 | 282,028 |
| 3 | Redis persistent TLS | 2.127 / 3.493 / 4.613 | 1.310 / 2.990 / 3.942 | 3.503 | 856 | 1.409 / 0.620 | 40.59 / 20.68 | — |
| 16 | EMDA batch record | 3.099 / 6.199 / 8.494 | 0.809 / 2.576 / 3.838 | 4.478 | 3,573 | 6.300 / 2.970 | 42.30 / 10.05 | 1,920,028 |
| 16 | EMDA point record | 2.916 / 4.855 / 6.227 | 0.775 / 2.370 / 3.452 | 4.157 | 3,849 | 5.909 / 2.710 | 42.26 / 10.37 | 1,504,028 |
| 16 | Redis persistent TLS | 3.262 / 5.728 / 7.502 | 3.254 / 5.626 / 7.445 | 6.857 | 2,334 | 8.299 / 1.680 | 44.12 / 22.11 | — |

At sixteen clients, the single-key log used 1,504,028 bytes rather
than 1,920,028 bytes. The record body saved 26 bytes per write
across the matrix. The candidate reached 3,849 keys/s versus
3,573 for the EMDA control and 2,334 for Redis. It lowered paired
EMDA write p50 by 0.341 ms and p99 by 1.020 ms, and lowered
median server CPU from 2.970 s to 2.710 s. It won all sixteen-client
paired write p50, p99, and completion comparisons against Redis.
Peak server RSS was 10.37 MiB for the candidate, 10.05 MiB for the
EMDA control, and 22.11 MiB for Redis.

At one and three clients the paired write median rose by 0.141 and
0.025 ms against the EMDA control. The candidate lost two of three
one-client medians and all three three-client medians against the
control. At three clients, Redis led the paired write median by
0.258 ms and EMDA led completion in all three pairs. These results
measure the service path. The
[embedded Pi comparison](../2026-11-30-kv-current-refresh-mixed/README.md)
establishes the outstanding SQLite targets separately.

Warnings-denied Clippy, 36 Rust tests, and three Python integration
tests passed. The direct path was adopted for lower log use, bounded
queue admission, and the observed sixteen-client gain. The
one- and three-client results establish the trade-off on this fixture.

[Verified summary](summary.json) · [Raw samples, tests, and replay](raw-results.tar.gz)
