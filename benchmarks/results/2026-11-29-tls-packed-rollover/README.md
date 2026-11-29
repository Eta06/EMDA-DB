# Background packed SQL rollover over hybrid TLS

Both locked release servers use `server,packed-sql`. Each fresh fixture
seeds 4,000 rows, prepares its authenticated packed projection offline,
then starts the service with the projection configured. It updates 1,025
distinct rows in batches of at most 64. Each batch is acknowledged and
followed by a scoped read that verifies the aggregate against an
independent calculation.

The baseline serves canonical reads after the overlay exceeds 1,024
rows. The candidate serves them while the background worker verifies,
publishes and attaches a new projection. The runner polls the artifact
every 5 ms. Observed publication time starts just before the read that
crosses the threshold. It includes that request and the polling delay.
After publication, the runner warms the query and times 300 reads with
four rotating parameter sets. It restarts the service and verifies
the aggregate and artifact bytes again. Six rounds alternate which
binary runs first.

The dedicated TLS test also verifies idle store release, a subsequent
wake, and graceful shutdown. A library test holds the file lock to
force a publication retry. It verifies canonical fallback while queued
and reattaches the rebuilt artifact after releasing the lock.

## Results

The baseline was `4d369a3d`. The candidate ran the engine changes
in `b0444efe`. The Apple M6 macOS fixture included one sequential
writer and one reader in the same client. The 1,800 timed reads per
binary all returned the expected result. Both versions retained
the expected aggregate and artifact bytes across restart.

| Measure | Baseline | Background rollover |
| --- | ---: | ---: |
| Read latency p50, all timed reads | 0.657 ms | 0.440 ms |
| Read latency p95, all timed reads | 0.783 ms | 0.954 ms |
| Read latency p95, first 50 per round | 0.855 ms | 1.141 ms |
| Read latency p95, last 150 per round | 0.710 ms | 0.470 ms |
| Server CPU per timed read | 339.3 µs | 246.6 µs |
| Server RSS sampled at the end | 9.62 MiB | 10.09 MiB |

The candidate artifact appeared in a median 146.1 ms across six
rounds (131.9–154.1 ms). The file observation measures publication
at the path. Directory synchronization and attachment can still
be in progress at that point. Candidate reads over 0.8 ms were
concentrated in the first 50 timed requests. The runner did not
instrument attachment, so the latency samples cannot establish
the cause of the transition tail.

The run leaves Linux timing, contention with simultaneous writers,
and power interruption during publication unmeasured. Capture of the
canonical prefix still uses the ordinary store's writer barrier.

## Reproduction

Build the two revisions with the same release configuration and save
each resulting server binary. Extract the runner from the
[raw archive](raw-results.tar.gz) and run it from the repository root
with an existing empty output directory and the Python SDK available.

```sh
cargo build --release --locked --features server,packed-sql --bin emda-server
PYTHONPATH=sdk/python:. python3.15 /path/to/measure.py /path/to/baseline /path/to/candidate /path/to/output
```
