# Durable SQL group commit with live-key caps

The server enforces per-store live-key count and byte caps. Previously those
caps made each writing transaction hold the exclusive writer lock until
acknowledgement. This revision checks membership at queue admission in
log order. It accounts for keys in both the active sync group and records
queued behind it. An earlier delete can free capacity for a later write.
Each intermediate state in an atomic batch must fit.

Four alternating pairs used separate release binaries on Apple M6, macOS
27.0 and APFS. The baseline was `8d4e06f2`. The Python 3.15 client used
one hybrid TLS connection per request. Both binaries used ECDSA P-256
certificates, X25519MLKEM768, the same project limits and the same SQL
requests. The fixture allowed 16,384 live keys per store, an 8 MiB
key-byte cap and four concurrent admitted project requests. Its SQL log
cap was 16 MiB. Each client wrote a disjoint set of primary keys.

Every response was validated. Each run then restarted the server and
verified the exact rows and values. Wall time and CPU bracket the
requests. Server CPU covers user and system CPU for the server process.
The p95 pools individual requests for each repeated-request case. The
whole-process RAM snapshots in the raw archive show endpoints.

Arrows read baseline → candidate. Wall and CPU are medians in milliseconds.

| Clients | Requests × rows per client | Wall ms | Request p95 ms | Server CPU ms | Client CPU ms |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 1 × 1 | 4.98 → 5.32 | — | 0.25 → 0.28 | 0.39 → 0.39 |
| 1 | 1,000 × 1 | 5,011.03 → 5,271.83 | 6.11 → 6.36 | 611.86 → 685.00 | 992.70 → 1,119.80 |
| 1 | 1 × 64 | 5.49 → 5.64 | — | 0.89 → 1.07 | 0.95 → 1.18 |
| 1 | 24 × 64 | 114.15 → 111.56 | 5.74 → 5.19 | 7.57 → 7.41 | 6.97 → 6.83 |
| 3 | 1 × 1 | 12.50 → 7.95 | — | 1.59 → 1.86 | 2.71 → 4.21 |
| 3 | 1,000 × 1 | 10,212.70 → 6,650.13 | 15.91 → 8.17 | 2,327.79 → 1,748.95 | 2,634.56 → 3,215.02 |
| 3 | 1 × 64 | 9.59 → 22.69 | — | 3.27 → 3.86 | 2.74 → 4.15 |
| 3 | 24 × 64 | 333.33 → 208.42 | 22.85 → 10.09 | 75.16 → 47.47 | 52.38 → 46.31 |

With three writers each making 1,000 one-row commits, elapsed time fell
35%, p95 fell 49%, and server CPU fell 25%. Client CPU rose 22%. With
one client making the same number of commits, elapsed time rose 5%.
The one-request-per-client 64-row case was slower in three of four pairs.
A separate six-pair series ran 24 atomic 64-row requests per client. Its
three-client run finished 37% sooner and used 37% less server CPU.
The two matrices verified 107,808 rows after restart.

The held-sync test exercised a queued overwrite, a queued delete and an
independent transaction at exact key-count and byte caps. It verified that
three records shared one sync, readers saw the previously published state
until sync completed, and reopening with the same caps recovered the
acknowledged values. The Linux process-kill suite exercised capped V2 and
V3 groups at append, witness and synchronization boundaries.

The [raw archive](raw-results.tar.gz) includes the exact patch, executable
hashes, all timing samples and the paired-run script. Build the baseline
and candidate with `cargo build --release --locked --features server --bin
emda-server` in separate checkouts. Run `run-pairs.sh` from the repository
root with both binaries and an output directory. Run `run-atomic-series.sh`
for the repeated 64-row workload. The scripts use
`scripts.benchmarks.emda_sql_service_resources` and Python TLS group
support.
