# Economy SQL queue timing during reclaim

The server here is a development build from faaa1e71 with the project.rs
change in this directory's commit. The version string is still 0.9.0.
The Linux binary digest is in binary.sha256 and each Mac row includes
its executable digest. The measured project.rs SHA-256 was
`c30582f111def98cd8fc2f7d2ffeba8ed8366ed3885173f8e20586e91c8a6c79`.

Each host ran A B B A with a 250 ms storage wait during reclaim.
A kept the default 50 ms combined statement and transaction queue budget.
B used 250 ms. The final controls used the default settings on economy
(no storage wait) and ordinary (no economy queues or reclaim).

Two clients per data type ran mixed CRUD over TLS in fresh stores. The
driver pauses 10 ms after a busy reply and moves on. Refusals change
subsequent operations. Each economy cycle ends with grant-zero reclaim.
Throughput includes maintenance time and counts successful operations.
Latency columns show the largest successful per-worker, per-operation
p99 and maximum in milliseconds. The p99 is not a pooled percentile.

## Linux x86-64

AtlasServer, two server CPUs, swap disabled, 64 MiB economy and 512 MiB
ordinary. The driver ran separately. Eight two-second intervals per load.
Each trial checked 6,144 positions before and after clean restart.
Memory is the load cgroup peak including file cache.

| Trial | Busy KV/doc/SQL | Completed/s | p99 | Max | MiB |
|---|---|---:|---:|---:|---:|
| A1 | 0/0/6 | 1,529 | 15.885 | 65.435 | 7.36 |
| B1 | 0/0/0 | 1,598 | 21.728 | 79.560 | 7.36 |
| B2 | 0/0/0 | 1,551 | 49.307 | 66.146 | 7.34 |
| A2 | 0/0/4 | 1,607 | 20.143 | 61.887 | 8.79 |
| No wait | 82/82/84 | 1,557 | 16.507 | 32.827 | 7.70 |
| Ordinary | 0/0/0 | 3,121 | 6.415 | 21.308 | 9.08 |

All ten A refusals were statement expirations. All 84 SQL refusals
with no reclaim wait occurred at storage acquisition. B avoided busy
replies in these trials, with higher worst bucket p99 and overlapping
throughput ranges. No OOM events or verification failures occurred.
Keep the 50 ms default. Consider 250 ms for applications that can
tolerate longer waits during maintenance. These small working sets,
six clients and two trials per arm cannot predict saturation, long
reclaim behavior, endurance or a general throughput gain.

## macOS arm64

Five one-second intervals with 384 positions checked before and after
clean restart. Memory is the largest server RSS sample at 250 ms intervals.
These runs have no container limit. Host timings and memory accounting
differ from Linux.

| Trial | Busy KV/doc/SQL | Completed/s | p99 | Max | MiB |
|---|---|---:|---:|---:|---:|
| A1 | 0/0/14 | 412 | 179.10 | 194.02 | 9.48 |
| B1 | 0/0/0 | 414 | 184.60 | 233.08 | 9.44 |
| B2 | 0/1/0 | 401 | 194.90 | 264.61 | 9.52 |
| A2 | 0/0/13 | 410 | 208.88 | 208.88 | 9.48 |
| No wait | 117/116/115 | 404 | 65.91 | 66.06 | 9.42 |
| Ordinary | 0/0/0 | 689 | 27.91 | 28.51 | 8.61 |

All 27 SQL refusals in A were statement queue expirations. In the
no-wait control, 114 SQL attempts failed to acquire storage and one
expired in the statement queue. The counters do not identify all
document or KV refusal causes. Overlapping an admin call alone cannot
establish causality.

## Reproduction

Run from the repository root. analyze.py checks the archived short runs
and prints the trial, completions/s, total busy, busy by KV/document/SQL,
statement expiry/full, transaction expiry/full and SQL storage busy
(empty tuple on ordinary), p99, max and memory in MiB.

```sh
r=benchmarks/results/2026-12-13-economy-admission
python3 -B "$r/analyze.py"
```

For new Linux trials use an isolated disk-backed workspace with the
pinned Docker images from the reclaim-wait build and docker_lab.py
available locally. Run on a disposable host with cgroup v2.

```sh
work=$(mktemp -d)
git archive HEAD Cargo.toml Cargo.lock src examples tests/fixtures scripts/benchmarks/kv_competitors sdk/python | tar -C "$work" -xf -
cp benchmarks/results/2026-12-13-reclaim-wait/build.sh "$r/trials.sh" "$work/"
(cd "$work" && sh build.sh && sh trials.sh)
```

For Mac use Python 3.15 with hybrid TLS support.

```sh
cargo build --locked --release --features server,packed-sql --bin emda-server
EMDA_SERVER="${CARGO_TARGET_DIR:-target}/release/emda-server" PYTHONPATH=.:sdk/python \
  python3.15 -B "$r/queues.py" > /tmp/emda-admission-$$.jsonl
```
