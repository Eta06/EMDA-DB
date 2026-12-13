# Checkpoint entry groups and 4 KiB file pages

A reader experiment at f64c913b on Atlas x86-64 Linux, ext4, two CPUs,
a 64 MiB cgroup and no swap per reader. The default layout remains
unchanged. The proposed grouping improved throughput in every round
against the same inline file with ordinary 4 KiB grouping. It nearly
doubled the block count and retained more memory. The compacted SQLite
control still had higher median throughput and faster full scans.

## Method

One binary, one embedded client and one million permuted 16-byte keys
with 64-byte values. Every process started after file-specific eviction
and a mincore check on the large fixture files. Open verifies EMDA's
checkpoint and log prefix and can repopulate pages. Each process checked
60,000 warmup reads and another 60,000 draws from the continuing seeded
sequence with replacement. Each expected value is the ordinal modulo
251 repeated 64 times. Scan runs separately checked strict order across
1,024-entry pages, the row count and a SHA-256 over length-prefixed keys
and values. Each full scan matched the same digest across engines.

- A uses default economy with a 32 KiB target, an 8 MiB verified block
  cache and log-backed values.
- B and C use the same reclaimed inline base with no retained verified
  blocks and a 4 KiB target. B packs whole entries until the next one
  would exceed the target. Its groups commonly touch two file pages.
- C splits before a crossing entry and again after it. This leaves
  at most one contained group and one crossing singleton per page.
  It falls back to ordinary grouping if twice the page count exceeds
  the configured block cap. The reader builds the same SHA-256 checks
  over the new boundaries. On-disk bytes and log verification are unchanged.
- D uses SQLite 3.54.1 WAL FULL, a WITHOUT ROWID table and a cached
  point query. E uses the same configuration after VACUUM INTO a new
  file with the same bundled SQLite, followed by integrity_check.

A and D have insertion-order preparation. B and C also paid for reclaim
and a 98,000,100-byte selected checkpoint plus a 101,000,028-byte log.
D used 99,119,104 bytes and E used 89,141,248 bytes. These sizes omit
auxiliary files. Only B versus C isolates grouping. Preparation and
maintenance ran under a separate 768 MiB ceiling outside reader timing.

## First series

Four balanced rounds of random reads. Medians per column include all
rounds, even the fourth where several processes stalled for over 200 ms
on individual reads. Rates, latency, process read bytes and RSS are for
the continuing pass. Requests per GET are guest cgroup io.stat rios
deltas on 254:0, which can include merged I/O or read-ahead. Total
seconds include open and both passes, summed per process before taking
the median. Scan seconds exclude open and come from six balanced rounds
on B, C and D.

| Arm | GET/s | p50 µs | p99 µs | Read MiB | Requests/GET | RSS MiB | Open s | Total s | Scan s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A | 2,883 | 325.2 | 1,801 | 214.5 | 0.802 | 12.64 | 0.852 | 47.87 | — |
| B | 3,506 | 32.7 | 2,215 | 346.3 | 0.698 | 6.21 | 1.490 | 35.53 | 1.096 |
| C | 5,720 | 11.4 | 1,046 | 188.7 | 0.563 | 7.71 | 2.429 | 21.89 | 1.071 |
| D | 6,135 | 15.8 | 1,041 | 186.5 | 0.561 | 7.06 | 0.001 | 23.73 | 23.485 |

B to C reduced median read volume by 45.5% and increased median GET/s
by 63.2%. The directory grew from 24,391 blocks and 2,403 KiB to 47,363
blocks and 3,758 KiB. Snapshot budgets depend on block count. The larger
directory, slower open, and untested cost under concurrent writes, folds
and reclaim preclude a general recommendation.

## Matched maintenance control

The difference in physical order strongly affected D's scan. We repeated
C alongside compacted SQLite E for six paired rounds in each workload.
The machines and binaries were unchanged. The host is shared. Compare
within each series and avoid extrapolating to production traffic.

| Arm | GET/s | p50 µs | p99 µs | Read MiB | Requests/GET | RSS MiB | Open s | Total s | Scan s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| C | 5,293 | 11.6 | 1,295 | 179.2 | 0.550 | 7.82 | 1.740 | 25.54 | 1.028 |
| E | 5,978 | 13.0 | 1,009 | 173.8 | 0.510 | 7.00 | 0.001 | 24.04 | 0.636 |

The initial comparison and maintenance control verified 3,360,000 point
reads and 30 million scanned records without OOM events. These tests
cover reads on prepared data. They do not qualify writes, durability,
large multi-tenant deployments or any default policy change.

## Linux random advice on the checkpoint

A second build compared C with R on the same page groups. R set
POSIX_FADV_RANDOM on the entire checkpoint after building the block
directory. Three C-R-R-C cycles for each workload, then three R-E-E-R
cycles for point reads only. Use each control from its own series.

| Comparison | GET/s | p99 µs | Read MiB | Requests/GET | Open s | Total s | Scan s |
|---|---:|---:|---:|---:|---:|---:|---:|
| C | 7,210 | 747 | 189.7 | 0.566 | 1.352 | 17.62 | 0.514 |
| R | 8,351 | 573 | 89.0 | 0.376 | 7.858 | 23.40 | 6.910 |
| R paired with E | 8,431 | 487 | 88.9 | 0.376 | 7.649 | 21.47 | — |
| E paired with R | 9,558 | 652 | 173.8 | 0.510 | 0.001 | 14.80 | — |

Reject advice on the shared file description. It cut continuing read
volume but also slowed sequential access during reserve initialization
and full scans. The separate descriptor experiment below addresses this
specific regression.

## Separate point-read file description

The final build compared three arms in all six permutations. C retains
standard advice. R opens the pinned file through /proc/self/fd, checks
device and inode, and applies random advice only to the new description.
Only the final point lookup uses that reader. Scans, open-time verification
and ambiguous directory probes keep the original descriptor. E reads the
compacted SQLite fixture again in this series.

| Arm | GET/s | p50 µs | p99 µs | Read MiB | Requests/GET | RSS MiB | Open s | Total s | Scan s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| C | 7,754 | 9.80 | 685 | 178.53 | 0.546 | 7.79 | 1.305 | 16.84 | 0.532 |
| R | 8,440 | 9.31 | 586 | 88.97 | 0.376 | 7.78 | 1.427 | 15.70 | 0.576 |
| E | 9,530 | 11.56 | 650 | 174.14 | 0.510 | 6.94 | 0.001 | 14.96 | 0.566 |

R beat C on continuing GET/s in all six rounds, with 8.8% higher
median throughput and 50.2% lower median read volume. R's median scan
took 8.4% longer than C and its median open took 9.3% longer. Against E,
R used fewer read bytes and had a lower median p99 but trailed by 11.4%
in throughput. Across all three builds 8,400,000 point reads and 60
million scanned rows passed verification. No cgroup reported an OOM.

The experimental patch requires procfs, file identity checks and one
additional descriptor per active index. It propagates reopen and advice
failures. A production implementation needs a tested fallback when the
optional descriptor is unavailable, limits on retained directory memory,
and measurements across snapshot retention, idle wake, maintenance and
mixed workloads. The large inline base also increases disk and write
costs. No experimental setting has been enabled in the shipped worker.

## Reproduce in a disposable Linux lab

Start with a private directory on ext4 with 4 KiB pages, cgroup v2,
Docker and the images cached. Use the same UID for the host driver and
the container-created data. Export f64c913b into this directory and copy
the files from this report to its root. The scripts need Python 3.9+
and Linux host access to the cgroup counters. Adjust the device check
and binary pins in analyze.py only for your own newly measured series.
The archived data uses the original digests. The consolidated driver
includes the subsequent scan, compacted and advice options.

```bash
set -eo pipefail
image=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
build_reader() {
  docker run --rm --pull=never --cpus=2 --memory=2500m --memory-swap=2500m \
    -w /lab -v "$PWD:/lab" -e CARGO_INCREMENTAL=0 "$image" \
    cargo build --locked --release --example economy_index_bench -j2
  cp target/release/examples/economy_index_bench .
  sha256sum economy_index_bench
}
git apply pages.patch
build_reader
python3 -I pages.py > stream.jsonl 2> setup.log
python3 -I pages.py --scan > scan.jsonl
mkdir data/compact
docker run --rm --pull=never --network=none --cpus=2 --memory=768m --memory-swap=768m \
  -w /lab -v "$PWD:/lab" "$image" sh -ec \
  'cc vacuum.c $(find target/release -name libsqlite3.a) -ldl -lm -lpthread -o vacuum && ./vacuum && wc -c data/compact/kv.sqlite' > vacuum.log
python3 -B compact.py > compact.jsonl
git apply random.patch
build_reader
python3 -B advice.py > reread.jsonl
python3 -B advice.py --paired > paired.jsonl
git apply -R random.patch
git apply split.patch
build_reader
python3 -B split.py > split.jsonl
```

Run `python3 analyze.py` against the archived reports. The script checks
order, binary identity, engine, memory limits, OOM counters, layout,
eviction for point reads, verification counts and scan digests.

Separately, on macOS arm64, 29 focused tests passed after applying
pages.patch alone with EMDA_PROBE_CHECKPOINT_BLOCK_BYTES=4096 and
EMDA_PROBE_PAGE_BLOCKS=1. In a scratch export append boundary.rs to
src/checkpoint_view.rs and run `cargo test --lib page_group_probe`
under those settings. This additional test passed for long common prefixes,
crossing singletons, fallback under a tight directory cap and a damaged
block. The Linux advice variants were exercised by the benchmark.
