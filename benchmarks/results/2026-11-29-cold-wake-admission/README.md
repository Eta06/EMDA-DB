# Cold project wake admission on macOS

The release server was built from `2b044b37577a13dabc32b624c65aa281719fd18c`
and run on Apple M6 with macOS 27.0 and APFS. The benchmark used strict
hybrid TLS on loopback with Python 3.15.2 and OpenSSL 4.1.0. Cold here
means project handles were closed. The experiment did not clear OS caches.

Each burst contained one read from each of eight closed projects and one
read from an always-on project. Each cold project had a 2,108,368-byte
encrypted data log. At most two projects could open at once. The two
configurations used the same seeded fixture in four blocks, six bursts per
block, with queue capacities `0, 8, 8, 0`. The probe checked each successful
response against the value acknowledged while seeding. Times cover TLS
handshake, request and response. Percentiles are nearest-rank and include
successful responses only.

| Wake queue capacity | Cold successes | Cold busy | Cold p50 | Cold p95 | Warm successes | Warm p95 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 24/96 | 72 | 12.91 ms | 20.34 ms | 12/12 | 4.07 ms |
| 8 | 96/96 | 0 | 21.24 ms | 43.93 ms | 12/12 | 3.72 ms |

The queue let the second and later groups of cold projects wait for an
open slot. All 96 cold reads completed with the queue enabled. The longer
cold tail includes the waiting requests. There were no timeouts. The warm
sample is a small co-run control for successful reads, not a latency SLA.
These results cover one log size and shared-process mode on one host.

Repeat from the repository root with Python 3.15 and a compatible OpenSSL:

```sh
cargo build --release --locked --features server --bin emda-server
PYTHONPATH=sdk/python python3.15 scripts/benchmarks/cold_wakes.py target/release/emda-server
```

The [raw samples](macos.json.gz) include each outcome and latency, fixture
dimensions, tool versions and the complete server SHA-256.

## Mixed log sizes and weighted admission

A release build from `c6c5f5b238a9da3d938b82c191869119e88b7577` ran on the
same Mac and TLS stack. In each burst, four projects had 16,866,408-byte
encrypted data logs and four had 2,108,368-byte logs. One always-on
project supplied the warm control. Both configurations used four wake
slots, a total weight budget of four and queue capacity eight. The four
blocks used heavy weights `1, 3, 3, 1`, twelve bursts per block. Light
projects always had weight one. A heavy weight of three admits at most one
heavy recovery at a time under this budget.

| Heavy weight | Group | Successful requests | p50 | p95 |
| ---: | --- | ---: | ---: | ---: |
| 1 | Heavy | 96/96 | 42.77 ms | 91.50 ms |
| 1 | Light | 96/96 | 26.78 ms | 96.63 ms |
| 1 | Warm | 24/24 | 3.05 ms | 3.47 ms |
| 3 | Heavy | 96/96 | 77.29 ms | 169.02 ms |
| 3 | Light | 96/96 | 55.42 ms | 111.90 ms |
| 3 | Warm | 24/24 | 3.04 ms | 3.53 ms |

All reads returned the seeded value. Limiting concurrent heavy recoveries
increased cold latency in this fixture. The run measures request latency
and completion. It does not measure CPU, peak memory or unbuffered I/O.

```sh
PYTHONPATH=sdk/python python3.15 scripts/benchmarks/cold_wakes.py \
  target/release/emda-server --mixed --concurrent-wakes 4 --rounds 12
```

See the [raw mixed-workload samples](macos-weighted.json.gz).

## Physical Linux reproduction

A Raspberry Pi 5 Model B Rev 1.1 ran Linux 6.12.47 on NVMe ext4 with
engine commit `7725985cf295833955326f6eca0fbdcccb8772f3`. The client used
Python 3.15.2 with OpenSSL 3.5.9 from the
[pinned Python distribution](https://github.com/astral-sh/python-build-standalone/releases/tag/20261124).
The fixture used the same log sizes, strict hybrid TLS, request counts,
concurrency limits and block ordering as the Mac experiment. Values are
latencies within this host and runtime. Project handles were verified
closed before each burst. OS caches were left in their normal state.

| Wake queue capacity | Cold successes | Cold busy | Cold p50 | Cold p95 | Warm successes | Warm p95 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 36/96 | 60 | 58.48 ms | 62.67 ms | 12/12 | 59.09 ms |
| 8 | 96/96 | 0 | 67.28 ms | 79.30 ms | 12/12 | 63.94 ms |

The enabled queue served all cold reads and both settings served the
warm control. All successful requests returned the seeded value. See the
[raw same-size Linux samples](raspberry-pi.json.gz).

| Heavy weight | Group | Successful requests | p50 | p95 |
| ---: | --- | ---: | ---: | ---: |
| 1 | Heavy | 96/96 | 85.72 ms | 100.97 ms |
| 1 | Light | 96/96 | 63.71 ms | 89.32 ms |
| 1 | Warm | 24/24 | 51.83 ms | 63.83 ms |
| 3 | Heavy | 96/96 | 116.87 ms | 162.11 ms |
| 3 | Light | 96/96 | 85.86 ms | 137.82 ms |
| 3 | Warm | 24/24 | 51.81 ms | 59.92 ms |

The [raw mixed-workload Linux samples](raspberry-pi-weighted.json.gz)
record all responses. Both configurations completed every request.
With a heavy weight of three, the p95 rose for both cold groups.
The release binary SHA-256 was
`aab2949699f7ec8dc3e33b06cc8072a59854f7b528d8e8bdd4dd6407d1e066d4`.
