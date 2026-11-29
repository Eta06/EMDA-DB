# Wake the packed SQL maintenance worker on rollover

Timed SQL reads signal the server's maintenance thread after
successfully queueing a rebuild. The signal is sent once when
the rebuild transitions to pending. Open projects share a single
worker. The 250 ms polling interval still catches queued work
after a retryable conflict or a wake that was still opening its store.
Publication keeps the same file and directory synchronization
and authenticated attachment.

## Phase measurements

A separate instrumented build of `ae9d56dd` timed six
rollovers and excluded all six offline preparations. Times below
are medians for sequential stages inside the worker on Apple M6
macOS. The instrumented build was used for attribution only.

| Phase | Median |
| --- | ---: |
| Check old file against canonical log | 1.31 ms |
| Capture new projection | 2.29 ms |
| Create stage, write and hash projection | 4.59 ms |
| Sync staged file | 2.68 ms |
| Rename stage | 0.30 ms |
| Sync directories | 3.82 ms |
| Verify authenticated file | 0.11 ms |
| Attach to canonical snapshot | 0.64 ms |

The worker phase measurements and the observed file-publication
latency show that waiting to start the work dominated the baseline
for this fixture. The observed file change marks the rename.
Directory synchronization and in-memory attachment may still be in
progress.

## Verification

macOS passed 14 packed-related library tests and all 32 TLS service
tests. The rollover service test also passed on a Linux aarch64 VM.
It checks verified results, artifact replacement, idle retirement
and wake, graceful shutdown, and fresh process restart.

## Matched hybrid TLS comparison

Both locked release binaries use `server,packed-sql`. Baseline
`ae9d56dd` and candidate `5e22fc29` each run six alternating rounds with
4,000 seeded rows, 1,025 distinct updates and 300 timed reads
per round. The runner checks the result of each read and polls
the file every 5 ms. It observes both versions publishing a new
artifact and verifies the expected rows and artifact after restart.
The comparison uses a single sequential writer and reader.

| Measure | Periodic worker | Signaled worker |
| --- | ---: | ---: |
| Time to observe artifact, median | 148.71 ms | 14.55 ms |
| Time to observe artifact, range | 115.22–154.91 ms | 8.66–30.31 ms |
| All timed reads, p50 | 0.441 ms | 0.446 ms |
| All timed reads, p95 | 0.970 ms | 0.734 ms |
| First 50 timed reads per round, p95 | 1.164 ms | 0.790 ms |
| Last 150 timed reads per round, p95 | 0.472 ms | 0.617 ms |
| Server CPU per timed read | 246.5 µs | 229.8 µs |
| Endpoint resident memory | 10.12 MiB | 10.04 MiB |

The publication observation fell 90.2% and pooled read p95
fell 24.4%. Later samples had a higher p95. The benchmark does
not measure writer latency during concurrent rollovers, pinpoint
the cause of later latency variation, or establish Linux timing.

## Reproduction

The [raw archive](raw-results.tar.gz) contains the paired samples
and binary hashes, the instrumented phase trace, and both runners.
From the repository root, run the paired comparison against the
saved release binaries with an existing empty output directory.

```sh
cargo build --release --locked --features server,packed-sql --bin emda-server
PYTHONPATH=sdk/python:. python3.15 /path/to/measure.py /path/to/baseline /path/to/candidate /path/to/output
```

Use `instrument_prior.py` in a disposable baseline source tree
to reproduce the phase markers. Pass the pre-background-rollover
binary from `4d369a3d` and the instrumented binary to
`measure_profile.py`. Redirect stderr then pass that log to
`summarize_phases.py`.
