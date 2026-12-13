# Moving SQL result strings into the response

The server previously converted cells to JSON values and serialized the
nested values again when building the response object. Moving the column
names, text cells and arrays directly into that object avoids the second
copy. The bounded wire serializer still handles escaping and frame limits.

Compared 6508ba79 with the change to protocol.rs in this commit. Release
builds ran on macOS arm64 with a single Python client over loopback TLS
and a fresh 384-row economy database per process. There was no memory
cap. Each adjacent pair of processes ran opposite builds. CPU is median
server milliseconds per 1,000 queries. Wins count adjacent pairs with
lower candidate CPU. Throughput includes client result checks. Latency
covers the SDK request and response.

| Run | Rows | CPU | CPU wins | Requests/s change | Median p99 change |
|---|---:|---:|---:|---:|---:|
| [First](multi.json) | 8 | 15.752 → 15.435 | 6/10 | +0.77% | −1.71% |
| First | 32 | 24.515 → 22.344 | 9/10 | +3.24% | −1.25% |
| First | 64 | 33.968 → 30.662 | 10/10 | +2.95% | −2.69% |
| [Repeat](repeat.json) | 8 | 15.930 → 15.583 | 12/12 | +0.83% | −0.45% |
| Repeat | 32 | 24.724 → 22.529 | 12/12 | +3.47% | −3.60% |
| Repeat | 64 | 34.108 → 30.871 | 12/12 | +3.32% | −4.43% |

The [point control](point.json) measured CPU changes of −0.89%, +0.51%
and −0.41% with one, two and three statements respectively. Throughput
changed by less than 0.2% for all three. This leaves the earlier
[Linux single-query slowdown](../2026-12-13-sql-linux) open.

All 360,000 point and 177,600 range requests matched expected columns,
row order, cell types and values. The Linux comparison and the larger
results here have different workloads. No conclusion about concurrent,
cold or disk-constrained traffic follows from this test.

## Reproduce

Build each revision using Rust 1.100.0 and
`cargo build --locked --release --features server,packed-sql --bin emda-server`.
Copy each executable to a separate path. From the repository root, set
BASE and NEW to their absolute paths. Use a temporary copy for the
range driver. Paths in the committed JSON were shortened.

```sh
set -eu
lab=$(mktemp -d)
driver=scripts/benchmarks/economy_sql_point.py
git archive 6508ba79 scripts sdk/python | tar xf - -C "$lab"
cp benchmarks/results/2026-12-13-sql-response/range.patch "$lab/"
cd "$lab"
python3.15 -B "$driver" "$BASE" "$NEW" --cycles 6 --json-out point.json
git apply --unidiff-zero range.patch
python3.15 -B "$driver" "$BASE" "$NEW" --cycles 5 --requests 800 --warmup 40 --json-out multi.json
python3.15 -B "$driver" "$BASE" "$NEW" --cycles 6 --requests 1800 --warmup 64 --json-out repeat.json
```
