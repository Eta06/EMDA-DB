# Short separators in point-read directories

Baseline d7b2b288 and the engine change in this commit. Both arms use
`economy-point`, the opt-in inline reader with zero retained block cache.
There are two changes to the allocation strategy.

- At most two groups start in any 4 KiB file page. Use this file-specific
  bound to cap vector growth in addition to the existing admission limits.
- In page groups, keep the shortest prefix of a block's first key that is
  strictly greater than the preceding block's last key. The first block
  keeps the existing rule. When the keys share 256 bytes the reader keeps
  the original full length and falls back to a verified block comparison.
  The prefix is only for routing. Missing keys in the gap may select a
  different block. Every lookup still checks the real entries.

## Results

Both platforms reported 4,224 → 2,627 KiB of directory capacity
(−37.8%) on the million-key fixture. Capacity includes unused allocator
space in the directory vectors. Resident memory fell less. The option
remains off by default.

| macOS metric, median | Baseline | Short separators |
|---|---:|---:|
| Read process peak RSS, KiB | 7,984 | 7,816 |
| Open, ms | 148 | 149 |
| Last pass mean, µs | 1.725 | 1.685 |
| Last pass p99, µs | 1.98 | 1.92 |
| Full point verification, wall seconds including open | 1.949 | 1.905 |
| Scan seconds | 0.1058 | 0.1055 |

| Linux continuing pass, both trials | Baseline | Short separators |
|---|---:|---:|
| Anonymous KiB | 4,024 / 4,020 | 3,408 / 3,412 |
| RSS KiB | 7,676 / 7,504 | 6,932 / 7,056 |
| GET/s | 14,428 / 7,818 | 15,426 / 14,339 |
| p99 µs | 287 / 746 | 273 / 287 |
| Read MiB | 87.85 / 87.72 | 86.86 / 86.62 |
| Separate scan seconds | 0.463 / 0.515 | 0.584 / 0.511 |

Linux anonymous memory dropped by 612 KiB at the median. The final
baseline throughput was well below its first observation. These two
samples per arm are insufficient for a speed ranking. Full scans on
Linux took longer on average in this series.

### Mixed writes with background maintenance

| Host and build | Operations/s | p99 ms | Maximum ms |
|---|---:|---:|---:|
| macOS baseline | 255 / 252 | 4.19 / 4.48 | 215 / 900 |
| macOS short separators | 250 / 248 | 7.06 / 4.58 | 1,075 / 1,035 |
| Linux baseline | 962 / 1,007 | 2.65 / 2.08 | 46.9 / 49.7 |
| Linux short separators | 1,002 / 1,038 | 2.09 / 1.87 | 43.0 / 46.2 |

All eight workloads passed the three exact checks per trial. No Linux
cgroup reported OOM. The largest Linux write-phase cgroup peaks were
10.35 MiB for baseline and 10.20 MiB for short separators. Median Mac
write process peak RSS fell from 8,328 to 8,136 KiB. Mac p99 grew by
34% at the median of two trials. Both builds exhibited large outliers.
The aggregate timings cannot identify which operation stalled or why.
Keep the option off by default pending further tail latency measurements.

## Method

The million-key fixture contains 16-byte permuted keys and 64-byte
values. One baseline setup per host prepares and reclaims it. All scan
runs check strict order and a SHA-256 over all length-prefixed keys and
values against the earlier SQLite and EMDA result. The same file has
47,363 groups in both arms. Value bytes repeat every 251 ordinals.
Long shared prefixes can save less memory or none.

Each host separately runs mixed writes in baseline, candidate, candidate,
baseline order. Each trial starts from a fresh baseline-prepared and
reclaimed 100,000-key store. One client performs 16,000 replacements,
4,000 deletes and 20,000 inserts while the maintenance worker runs.
After closing, the writer build checks all 120,000 positions, reclaims
and checks all positions again. The other build then reopens and checks
them a third time. Expected results are 116,000 live values including
versioned payloads and 4,000 missing keys. This tests cross-build
reopen within the 0.9 development series. It does not cover multiple
writers, real power loss or an upgrade between released versions.

### macOS arm64

Three ABBA cycles with six processes per arm for each million-key phase.
The read command checks lengths of returned values and repeats the same
20,000 draws three times. The last pass supplies timing. The evict call
has no effect on macOS. Separate verify-grown processes check every key
and value in ordinal order. Scan time excludes open. Peak RSS comes from
wait4, which reports bytes on macOS. Ignore the example's Linux-only
resource fields on Mac. No memory cap was applied.

### Linux x86-64

Atlas with 4 KiB pages, two CPUs and no swap. One ABBA cycle. The
million-key preparation and initial reclaim have 768 MiB each. Scans,
streams and all smaller mixed workload phases run with 64 MiB each.
The driver requests eviction only for fixture files before scan and
read-stream. It checks large-file residency before open. Opening can
warm the file cache. Streams verify 60,000 warmup and 60,000 continuing
draws per process. Cgroup peak includes file cache. The host is shared.

## Reproduction

Run each series in its own fresh private directory. For the archived
measurement both binaries used the same Cargo.lock and Rust 1.100.0.
Build identities are recorded in the JSONL files. Analyze them with
`python3 analyze.py` and `python3 analyze_linux.py` in this directory.

For macOS, build the baseline and candidate separately with
`CARGO_INCREMENTAL=0 cargo build --offline --release --locked --example economy_index_bench -j4`.
Copy the resulting example binaries as base and new next to measure.py
in the private directory. With Python 3.15 run

```sh
python3.15 -B measure.py --prepare > setup.jsonl
python3.15 -B measure.py > trials.jsonl
```

The original Mac setup invoked base directly for these same prepare and
reclaim commands. Extra read and verify-grown smoke runs preceded the
recorded series. The script includes the setup commands for convenience.

On Linux with cgroup v2, Docker, cached images and a UID matching the
owner of the generated files, export baseline Cargo.toml, Cargo.lock,
src, examples and tests/fixtures into the scratch directory. Copy the
candidate src/checkpoint.rs and src/checkpoint_view.rs into candidate/
under it. Copy build.sh, linux.py and the earlier
[pages.py](../2026-12-13-page-groups/pages.py) into the scratch root.
Run `sh build.sh > linux.jsonl`. The second build uses the dependency
cache of the first. All trial containers run without networking.
