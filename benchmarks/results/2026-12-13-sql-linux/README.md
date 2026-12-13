# Economy SQL statement reuse under a 64 MiB Linux limit

The baseline is c112da9b and the candidate is 26dd933c, including the
two-entry statement and plan caches from 8caaf02a. Both builds report
0.9.0. The executable and SDK digests are in each report. These builds
precede the 17-byte checkpoint comparison change.

On Atlas Linux x86-64, one Python TLS client in a separate container
checked 5,000 results per schedule after 128 warmup requests against
512 rows. Each process ran one repeated query, two alternating queries,
then a three-query cycle. Session rotation occurs in the second cell.
The worker had a two-CPU quota, 64 MiB memory limit and zero swap.
CPU measures the worker cgroup over the timed schedule. Throughput
includes client verification. Other host activity was uncontrolled.

## Default CPU placement

The first [four ABBA cycles](linux.json) showed a 14.92% reduction
in alternating CPU cost and 0.78% lower throughput. A second
[eight cycles](repeat.json) with the same executables showed 27.14%
lower CPU and 18.76% higher throughput. Repeated query throughput
fell 6.44% and 5.67% respectively. Keep both series for comparison.

Combined medians of 24 processes per build. CPU is milliseconds per
1,000 requests. Latency is the median of per-process p99s in µs.
Wins count adjacent pairs with lower candidate CPU cost.

| Cycle | Requests/s | CPU | p99 | CPU wins |
|---|---:|---:|---:|---:|
| One | 5,831 → 5,430 | 63.34 → 67.90 | 296.87 → 324.49 | 10/24 |
| Two | 4,724 → 5,227 | 96.41 → 73.56 | 348.58 → 337.38 | 23/24 |
| Three | 4,710 → 4,788 | 95.20 → 95.20 | 350.64 → 354.38 | 14/24 |

## CPU placement control

A separate [eight cycles](pinned.json) restricted the server to CPUs
4 and 5 and the client to CPU 6. These CPUs were shared with host tasks.

| Cycle | Requests/s | CPU | p99 | CPU wins |
|---|---:|---:|---:|---:|
| One | 5,787 → 5,666 | 64.99 → 65.65 | 318.55 → 318.63 | 7/16 |
| Two | 4,912 → 5,387 | 93.04 → 72.04 | 348.09 → 332.73 | 16/16 |
| Three | 4,845 → 4,835 | 94.96 → 91.97 | 348.29 → 348.33 | 10/16 |

Alternating CPU dropped 22.58% and throughput rose 9.67%. Single-query
throughput was 2.10% lower with eight wins out of sixteen. The magnitude
of the single-query regression varied with placement. The results cannot
establish a cause. Recheck repeated reads before promotion. Keep the
two-query optimization for its consistent reduction in CPU cost for
this specific workload. Across all 80 processes, 1,200,000 timed results
matched, peak cgroup usage stayed below 10 MiB and no OOM occurred.

## Reproduction

Run in a clean Linux checkout with Docker, cgroup v2, the pinned
images local and CPUs 4–6 available. Use a private disk scratch directory
on a host where Docker can bind the server's cpu.stat. The build
containers download locked dependencies. The test containers use an
isolated network namespace. Keep default and pinned reports separate.

```sh
out=benchmarks/results/2026-12-13-sql-linux
lab=$(mktemp -d /var/tmp/emda-sql.XXXXXXXX)
mkdir "$lab/baseline" "$lab/candidate"
git archive c112da9b Cargo.toml Cargo.lock src examples tests/fixtures | tar xf - -C "$lab/baseline"
git archive 26dd933c Cargo.toml Cargo.lock src examples tests/fixtures scripts sdk/python | tar xf - -C "$lab/candidate"
cp "$out/driver.sh" "$out/pinned.sh" "$out/compare.py" "$lab/"
cd "$lab"
sh driver.sh
export TMPDIR="$PWD/scratch"
(cd candidate && python3 -B -m scripts.benchmarks.economy_sql_linux ../baseline-server ../candidate-server --cycles 8) > repeat.json
sh pinned.sh
python3 compare.py linux.json repeat.json
python3 compare.py pinned.json
```
