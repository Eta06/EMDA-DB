# Warm analytical comparison on 50,000 rows

Three fresh fixtures per engine ran serially on Apple M6, macOS 27.0
and APFS. EMDA used `e9c1b75500e16b4db0a1bc5798421ccb74a55d88`.
PostgreSQL was 19.0 and pgrust was 0.4-beta, build `20911cc`. Both servers
used PostgreSQL 19.0 `pgbench` over a private Unix socket. EMDA ran through
the embedded Rust SQL API. The servers used serializable isolation and
`fsync_writethrough`. Reported `jit` was on for pgrust and off for stock
PostgreSQL. The columnar fact table used `pgrcolumnar` with `id NOT NULL`.
The row engines enforced a primary key on the same unique IDs. The analytical
queries did not look up the fact table by its key.

The [fixture manifest](workload.json) defines the four queries and their
expected result rows, calculated independently from generated input. All
four timed configurations returned the expected scan aggregate, selective
aggregate, 64 groups and eight joined groups. EMDA checked every timed read. The server
harness verified results and retained `EXPLAIN (ANALYZE, BUFFERS)` before
each series of 30 reads. The figures below are pooled medians over 90
samples per case in microseconds.

| Workload | EMDA ordinary | PostgreSQL 19 | pgrust row | pgrust columnar |
| --- | ---: | ---: | ---: | ---: |
| Scan with MIN, MAX and SUM | 6,604.42 | 1,211.00 | 341.00 | 23.00 |
| Filtered COUNT and SUM | 6,429.27 | 880.50 | 346.00 | 44.00 |
| Grouped COUNT and SUM | 7,208.06 | 2,311.00 | 413.00 | 118.00 |
| Join followed by grouping | 10,003.96 | 2,417.50 | 541.50 | 213.00 |

EMDA used `max_visited_rows=131072` and `max_sort_rows=131072` for the
analytical fixture and reserved up to 50,128 transaction snapshot keys.
Its checkpoint backend hit the transaction range-observation limit on
all four queries in all three fixtures. The raw results preserve these
failures. The measurements cover a warm synthetic workload. The vendor's
[cold ClickBench comparisons](https://github.com/malisper/pgrust#performance)
use a different fixture and host. CPU and peak memory were outside this
round's measurement scope.

## Reproduction

```sh
python3 -m scripts.benchmarks.sql_analytical "$WORK/workload.json"
cargo build --locked --release --example sql_analytical_bench
target/release/examples/sql_analytical_bench "$WORK/workload.json"
python3 -m scripts.benchmarks.sql_analytical "$WORK/workload.json" \
  --backend postgresql --server-bin "$PG19_BIN" --client-bin "$PG19_BIN" --work "$WORK/pg"
python3 -m scripts.benchmarks.sql_analytical "$WORK/workload.json" \
  --backend pgrust-columnar --server-bin "$PGRUST_BIN" --client-bin "$PG19_BIN" --work "$WORK/pgrust-columnar"
```

For the pgrust row case select `pgrust-row` and a fresh work directory.
Round order began with PostgreSQL, EMDA, columnar, row, then row,
columnar, EMDA, PostgreSQL, then EMDA, PostgreSQL, row, columnar.
The EMDA executable SHA-256 was
`d67479fb29791342987caf53fc903cbbfa122437cf1b34547223d7c8d702362c`.
Raw data and plans are available for [EMDA](emda.jsonl.gz),
[PostgreSQL](postgresql.jsonl.gz), [pgrust row](pgrust-row.jsonl.gz) and
[pgrust columnar](pgrust-columnar.jsonl.gz).
