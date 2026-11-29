# Paired SQL row-store measurements

The benchmark used one Apple M6 host, macOS 27.0 and APFS, with sequential
single-client runs over three fresh fixtures per backend. Engine versions
were EMDA-DB `ed7c494ffe4bc7b2387764d666ecf3bbfefc4f2c`,
[pgrust 0.4-beta](https://github.com/malisper/pgrust) build `20911cc`
with PostgreSQL 18.6-compatible row storage, and
[PostgreSQL 19.0](https://www.postgresql.org/support/versioning/) from Homebrew.
The [benchmark harness patch](harness.patch.gz) records changes applied to
the EMDA checkout for this run. The backend order was PostgreSQL, EMDA,
pgrust, then pgrust, PostgreSQL, EMDA, then EMDA, pgrust, PostgreSQL.

Each main table held 10,000 rows. The join fixtures used 2,000 users,
4,000 orders and 50 teams. Both PostgreSQL-compatible servers used the
same PostgreSQL 19.0 `pgbench` client, prepared protocol and private Unix
socket. EMDA ran in process through the Rust SQL API. The common point,
range and join cases used deterministic key sequences. The server and
embedded harnesses schedule operations differently. The indexed insert
fixtures use different new key sequences and are retained in the raw
records for independent analysis. Stock PostgreSQL and pgrust reported
`fsync=on`, `synchronous_commit=on`, `full_page_writes=on`,
`wal_sync_method=fsync_writethrough`, `io_method=sync` and serializable
transactions. EMDA used its regular durable Apple flush path. `SHOW jit`
returned `on` for pgrust and `off` for PostgreSQL. No per-query JIT claim
is inferred from that setting. All runs verified a full-scan result count
of 3,303. The ordinary EMDA indexed fixture hit its snapshot key cap in
each run, so the secondary range row reports checkpoint-backed EMDA.

Median latency in microseconds across the raw samples. Values are per
statement except for the explicitly labeled ten-update transaction.

| Workload | EMDA ordinary | EMDA checkpoint | PostgreSQL 19.0 | pgrust 0.4-beta |
| --- | ---: | ---: | ---: | ---: |
| SQL primary-key read | 32.54 | 32.81 | 10.00 | 16.00 |
| Secondary range, 10 rows | — | 68.81 | 18.00 | 22.00 |
| Durable insert | 3,043.33 | 3,049.96 | 3,007.50 | 3,014.00 |
| Durable primary-key update | 3,762.48 | 3,054.21 | 3,080.50 | 3,072.50 |
| Ten-update durable transaction | 3,995.94 | 3,976.23 | 3,885.50 | 3,852.00 |
| Full scan, selected row IDs | 2,417.94 | 2,848.19 | 694.00 | 439.50 |
| `COUNT(*)` | 32.88 | 133.98 | 369.00 | 175.50 |
| `GROUP BY`, 100 groups | 2,128.92 | 2,261.73 | 715.50 | 271.00 |
| Primary-key point join | 10.27 | 14.44 | 15.00 | 21.00 |
| Three-table join | 106.42 | 235.75 | 34.50 | 42.00 |

A no-table round trip measured 8 µs on PostgreSQL and 10 µs on pgrust.
The table includes these transport costs. The first profile targets are
EMDA's point and range read overhead, full scans and grouping, and the
ordinary store's update path. This run did not measure cold analytical
storage, pgrust's columnar engine, or large multi-client throughput.

## Reproduction and evidence

Use a fresh workspace for each invocation. Run the executables in the
recorded order to avoid simultaneous benchmark load.

```sh
cargo build --release --locked --example sql_bench --example sql_join_bench
target/release/examples/sql_bench "$WORK" 10000 100
target/release/examples/sql_join_bench "$WORK" 2000 100
python3 -m scripts.benchmarks.sql_postgres "$PG19_BIN" "$WORK/pg" "$WORK/pg.jsonl"
python3 -m scripts.benchmarks.sql_postgres "$PGRUST_BIN" "$WORK/pgrust" "$WORK/pgrust.jsonl" \
  --client-bin "$PG19_BIN" --backend pgrust
```

Raw records include [EMDA and SQLite SQL](emda.jsonl.gz),
[EMDA and SQLite joins](emda-join.jsonl.gz), [PostgreSQL](postgresql.jsonl.gz)
and [pgrust](pgrust.jsonl.gz). The server records include `pgbench` reports.

| Artifact | SHA-256 |
| --- | --- |
| pgrust release tarball | `882bb8db37bd7053821d72d75084b9a98b3383117beb7ddc13cff6725c9431f2` |
| pgrust server | `3a2c3adecf409220db3264386cf30a68b7ae58eb39947d2d1b0cba5e7acd1b91` |
| PostgreSQL server | `f9190ba276439bb5f6c78d6aedcf86b2117cc06c68aa74ecb72cda9a395a60d1` |
| PostgreSQL client `pgbench` | `a8ffbb4052f5415dd5ee079ce61275eb500dc51b91ba87f02fc87a2855956093` |
| EMDA `sql_bench` | `7988e8922a0201b1d4037f29138bba9abacce824a10961b94f0262f733f69676` |
| EMDA `sql_join_bench` | `61da2475057c84d1aa075fa233103ff241ecfc37b91cf44905f44d87c84b9bbb` |
