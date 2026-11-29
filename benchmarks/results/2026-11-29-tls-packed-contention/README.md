# Packed SQL rollover with concurrent TLS writers on Linux

After a retryable conflict or busy file lock, maintenance now waits
5 ms before retrying. The delay doubles when successive passes
need a retry, up to the normal 250 ms idle polling interval. A new
rollover can still wake the worker. The same canonical validation,
file and directory synchronization, and authenticated attachment
apply to every publication.

## Fixture

The Linux aarch64 VM runs an ext4 fixture on its virtual disk.
All three release servers use the same Cargo lock and opt-in
`server,packed-sql` features. The periodic baseline is `ae9d56dd`.
The notified worker is `e5544b73`. The adaptive worker is
`cbb388d5`. Six rounds cover all six orders of the binaries,
alternating which workload runs first. Each cell seeds 4,096 rows
and prepares a fresh authenticated artifact.

The fixture applies 1,024 unique updates with verified reads
between batches, then acknowledges the one-row write that brings
the total to 1,025. Two readers then start issuing grouped aggregates.
In the concurrent workload, two writers also start at that point
and each commits 32 independent 16-row batches in disjoint key
ranges. A definite conflict or busy response can be retried. An
unknown outcome fails the run. Every successful result must match
whole update batches with monotonic totals per reader.
After restart, an independent query checks every individual score
and the artifact bytes must match.

The benchmark client uses Python 3.14 with OpenSSL 4.0.3. The
server only accepts TLS 1.3 with X25519MLKEM768 and AES-256-GCM.
The client checks the cipher and verifies the fixture certificate.
Latency includes authentication and framing. The publication clock
starts immediately after the threshold write's acknowledgement and
includes the trigger read and up to one nominal 3 ms poll. It
observes the new file before attachment necessarily completes.

## Results

| Metric | Periodic | Notified | Adaptive retry |
| --- | ---: | ---: | ---: |
| Publication p50, two readers | 209.54 ms | 3.25 ms | 3.25 ms |
| Publication p50, two writers and two readers | 208.20 ms | 255.45 ms | 8.16 ms |
| Publication range, two writers and two readers | 207.68–463.85 ms | 6.60–257.96 ms | 6.49–9.88 ms |
| Successful write p50 / p95 / p99 | 0.901 / 1.560 / 7.329 ms | 0.925 / 1.471 / 1.957 ms | 0.875 / 1.461 / 3.859 ms |
| Successful read p50 / p95 / p99 with writers | 0.722 / 1.450 / 1.725 ms | 0.734 / 1.418 / 1.809 ms | 0.656 / 1.358 / 1.728 ms |
| Successful read p95 without writers | 2.332 ms | 2.507 ms | 2.525 ms |
| Write conflicts with writers | 5 | 6 | 5 |
| Read conflicts with writers | 65 | 52 | 29 |
| Median server CPU through concurrent window | 150 ms | 150 ms | 130 ms |
| Median peak server RSS with writers | 19.53 MiB | 19.40 MiB | 20.13 MiB |

All 1,152 measured write batches were acknowledged, and all
147,456 rows matched the oracle after restarting the 36 fixtures.
The adaptive worker published before both writers' last acknowledgements
in all six concurrent rounds. It reduced the publication median
31.3-fold against the notified worker. Successful write p95 was
similar, and write p99 increased against that same control.
The VM does not establish bare-metal write performance or qualify
physical power loss. The CPU counters have a 10 ms resolution.

## Reproduction

Build each revision in an independent target directory so Cargo
cannot reuse the previous executable. The runner also refuses
binaries with identical SHA-256 hashes. After extracting the
[raw archive](raw-results.tar.gz), run from the repository root
with an empty disposable fixture directory.

```sh
cargo build --release --locked --features server,packed-sql --bin emda-server
PYTHONPATH=sdk/python:. python3 /path/to/measure_contention.py /path/to/fixtures /path/to/samples.json 6 \
  periodic=/path/to/periodic notified=/path/to/notified adaptive=/path/to/adaptive
python3 /path/to/summarize.py /path/to/samples.json
```
