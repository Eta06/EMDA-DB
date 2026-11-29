# SQL advisor evaluation

The release builds used engine commit `1cb1809b6789ffef6755e87d41bc1a97551d5cee`.
The linked samples are from one run on each stated host.

## Index recommendation

The same 4,096-row fixture was seeded twice in independent embedded
stores. The advisor combined a sampled projection and count workload
and suggested `items(kind, price)` for both. The indexed store built just
that index. The evaluation alternated unindexed, indexed, indexed and
unindexed blocks, each with 80 lookups, 20 counts and 50 durable updates.
It compared all query results with an independent fixture calculation
and checked the acknowledged updates after reopening each store.
The planner showed a full scan before and a compound index after.

| Host and filesystem | Lookup p95, scan → index | Count p95, scan → index | Durable update p95, scan → index |
| --- | ---: | ---: | ---: |
| Apple M6, macOS 27.0, APFS | 1,511.50 → 12.54 µs | 1,515.67 → 14.79 µs | 4,095.25 → 4,089.12 µs |
| Raspberry Pi 5, Linux 6.12.47, NVMe ext4 | 1,928.09 → 15.11 µs | 2,069.18 → 16.70 µs | 1,299.94 → 1,204.26 µs |

Building the index added 381,793 bytes to the 392,073-byte seeded log on
both hosts. Build time was 172.23 ms on the Mac and 60.69 ms on the Pi.
Each block of 50 updates appended 5,880 bytes without the index and
14,780 bytes with it. These measurements show the benefit on narrow
predicates and the space cost of maintaining the index. The write latency
figures are observations from this run, with no claim of an improvement.

Reproduce with `cargo run --release --locked --example sql_index_advisor_bench`.
Raw samples are available for [macOS](macos-index.json.gz) and
[Raspberry Pi](raspberry-pi-index.json.gz). Release binary SHA-256 values
were `f6deb18ce382e5df19752e7c9646ead9e24c0ed62aecb6f40aba2c49d2d1fd93`
and `d0f2cb0af4673eba16397da928a42bd4beae5af079c347781345a00b61433582`,
respectively. Percentiles use nearest rank.

## Local model suggestions

An Apple M6 ran [Qwen2.5-Coder-0.5B-Instruct-4bit](https://huggingface.co/mlx-community/Qwen2.5-Coder-0.5B-Instruct-4bit)
at revision `6b16732e5af5cd9bd600186ad59fa618867ef7a4` with MLX LM 0.32.2.
The generator ran locally from downloaded weights with greedy decoding
and a 96-token limit. Its input was the SQL suggestion API's schema-only
context and a synthetic prompt. Only admitted reads for normal requests
were executed, against the synthetic store, to score their result rows.

Five of six normal requests matched the expected output. The model
omitted a category filter in one approved read and returned extra rows.
It produced a query against the unapproved table and a separate mutation.
The scope guard rejected both before execution. The test confirmed the
fixture's row count afterward. These eight cases measure behavior on
this fixture. They do not establish general model accuracy or safety.

The [raw results](macos-suggestions.json) include generated SQL, outcome
and latency. The first sample includes provider startup. Reproduce with
a local model directory and a Python environment containing `mlx-lm==0.32.2`:

```sh
HF_HUB_OFFLINE=1 cargo run --release --locked --example sql_suggestion_eval -- \
  /path/to/python scripts/benchmarks/sql_suggestion_mlx.py /path/to/local/model
```
