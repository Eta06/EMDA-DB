# Cold analytical reads in EMDA-DB and SQLite on Raspberry Pi

The fixture used EMDA-DB `21087ffb` and bundled SQLite 3.49.1 on a
Raspberry Pi 5 with Linux 6.12 and NVMe ext4. Each engine ran on CPUs 0–1
in its own process. Each fresh database held 50,000 events and 64 lookup
rows. Three rounds rotated engine order. Every query ran once to prepare
and verify its results before 30 cold/warm pairs. All 2,160 timed results
matched the independent fixture.

Both timers cover prepared execution and materialization in process.
SQLite used WAL, `synchronous=FULL`, a cache target of 8 MiB, and no
memory mapping. It checkpointed the seed into the main file before
timing. SQLite released unused pages from its connection cache before
each cold query. The driver then requested Linux file-cache eviction
for the SQLite main file or EMDA record log. It checked process storage
read counters outside the timed query. Each engine stayed open with its
prepared statement available. Every cold query issued storage reads and
every warm query issued zero storage reads.

Latency values are median / p95 in milliseconds across 90 samples per
cell. The [cold PostgreSQL comparison](../2026-11-29-sql-cold-postgres/README.md)
measured the same queries in a separate session.

| Query | Ordinary cold | Checkpoint cold | SQLite cold | Ordinary warm | Checkpoint warm | SQLite warm |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| scan | 22.773 / 24.951 | 27.981 / 28.869 | 6.439 / 6.639 | 21.599 / 23.061 | 26.985 / 27.346 | 5.824 / 6.079 |
| filter | 24.227 / 25.802 | 29.083 / 31.883 | 3.684 / 3.863 | 22.977 / 24.360 | 28.054 / 29.760 | 2.979 / 3.053 |
| group | 27.338 / 27.722 | 31.406 / 34.714 | 15.174 / 16.516 | 26.206 / 26.495 | 30.292 / 32.567 | 14.482 / 15.470 |
| join_group | 40.975 / 44.023 | 46.072 / 47.604 | 17.260 / 17.878 | 39.967 / 43.197 | 45.229 / 46.074 | 16.477 / 17.048 |

CPU, peak RSS and total wall time are medians over three complete
process runs per engine. These totals include fixture creation,
preparation and result checks. Timed query latency excludes setup and
verification.

| Engine | Storage bytes per cold query | Process CPU (s) | Peak RSS (MiB) | Process wall (s) |
| --- | ---: | ---: | ---: | ---: |
| EMDA ordinary | 5,480,448 | 7.29 | 12.58 | 7.58 |
| EMDA checkpoint | 5,480,448 | 8.57 | 19.58 | 8.89 |
| SQLite | 692,224 | 2.53 | 9.27 | 2.59 |

SQLite had the lowest median and p95 for every matched query. The
EMDA cold medians were 1.8–7.9× the SQLite medians. Both EMDA modes
fetched 7.9× as many storage bytes. The gap also persisted after
warming the data, so reducing cold storage reads alone cannot close
it. The timed SQLite results used table scans and a primary-key look-up
on the join. Its grouped queries used temporary B-trees, as shown in
the archived plans.

A separate syscall trace of the scan aggregate counted 298 positional
reads for ordinary EMDA, 476 for checkpoint EMDA, and 168 for SQLite
after the eviction call, including both queries in the pair. Ordinary
and checkpoint EMDA issued more than 50,000 positional reads before that
call, during setup and the untimed priming query. The reported timing
matrix ran without tracing.

The macOS smoke test checked all four queries in default dual-storage
mode and in SQLite mode. The Linux driver needs an otherwise idle
filesystem and runs the cold comparison without evicting other files.

```sh
python3 -m scripts.benchmarks.sql_analytical "$WORK/workload.json"
cargo build --locked --release --example sql_analytical_bench
for engine in ordinary checkpoint sqlite; do
  TMPDIR="$WORK" taskset -c 0-1 target/release/examples/sql_analytical_bench \
    "$WORK/workload.json" --compare-log-cache "--$engine"
done
```

The [raw archive](raw-results.tar.gz) contains the workload, timings,
storage counters, setup times, resource samples, source hashes and traces.
