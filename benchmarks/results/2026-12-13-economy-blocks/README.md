# Verified checkpoint blocks at one million keys

We separated two questions. How does the choice of block size affect
lookup cost? How much spare capacity does the directory retain after
opening the checkpoint? The block-size comparisons use commit 55f70acb
throughout. The directory experiment compares that commit to the
allocation change in this report. All builds use the default features
of the release example `economy_index_bench`.

## Directory allocation

For the last allocation, bound the number of additional slots by the
remaining file length and the minimum distance between slots. This keeps
geometric growth for earlier allocations. The configured limits remain
authoritative. It changes neither the block boundaries nor the disk format.

| Block target | Blocks | Previous directory KiB | New directory KiB |
|---|---:|---:|---:|
| 32 KiB default | 1,039 | 272 | 217 |
| 4 KiB probe | 8,334 | 1,280 | 848 |

[Directory statistics](directory.log) measure vector capacities including
the first-key and landmark arrays. RSS and disk counters from the Linux
`read` driver are unavailable on this Mac and its zeroes should be ignored.
We used that command only for the directory counters. A separate
[byte-checked run](checks.jsonl) matched every value, hit count, miss
count and cached byte count in 480,000 lookups on the same Mac fixture.
The raw rows are ordered by target (32 then 4 KiB), build (base, new,
new, base), then phase (warmup, wide, hot). No process memory reduction
is inferred from a change in reserved capacity.

To repeat, save the two release example binaries as base and new. Prepare
one fixture in an empty working directory. Run the loops separately.

```sh
./base economy fixture 1000000 prepare
for size in 32768 4096; do
  for build in base new; do
    echo "$build $size"
    EMDA_PROBE_CHECKPOINT_BLOCK_BYTES=$size "./$build" economy fixture 1000000 read
  done
done
for size in 32768 4096; do
  for build in base new new base; do
    EMDA_PROBE_CHECKPOINT_BLOCK_BYTES=$size "./$build" economy fixture 1000000 cache-read
  done
done
```

## Mac arm64 with no memory cap

[First series](mac.jsonl) and [repeat](mac-repeat.jsonl) each used four
order-balanced rounds on a separate freshly prepared fixture, one process
at a time. The repeat uses [mac.py](mac.py), which records child resource
usage with wait4 and collects stdout in a file instead of the initial pipe.
Run it from an empty directory with the absolute binary path as argument,
redirecting stdout outside that directory. Rust 1.100.0, Python 3.15.2.

Each process verifies 20,000 deterministic random GETs, repeats the same
sequence (wide), then reads 20,000 times from 64 keys (hot). The table shows
medians per series. CPU seconds cover the whole process. The 8 MiB verified
cache cannot hold the full index. The OS can cache both files.

| KiB | Wide GET/s | Repeat series GET/s | Wide p99 µs, first series | Hot GET/s, first series | CPU s, first series | Peak RSS MiB, first series |
|---|---:|---:|---:|---:|---:|---:|
| 32 | 111,278 | 110,451 | 14.10 | 1,876,220 | 0.446 | 11.78 |
| 16 | 195,252 | 194,012 | 7.77 | 1,940,396 | 0.292 | 11.89 |
| 8 | 318,298 | 315,123 | 4.67 | 1,997,649 | 0.212 | 12.31 |
| 4 | 476,517 | 473,213 | 3.00 | 2,047,534 | 0.171 | 12.75 |

## Atlas Linux x86-64 with 64 MiB and no swap

Build in `rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94`
with `cargo build --locked --release --example economy_index_bench -j2`.
Copy the executable and [linux.py](linux.py) into an empty lab on a Docker
host with the driver’s Debian image present. Run `python3 -I linux.py`
and capture stdout. Run [report.py](report.py) beside the raw JSONL files
to validate the rotations and compute medians.

We prepared SQLite WAL FULL and one ordinary-layout economy fixture with
inline values off, each under a separate 768 MiB limit. Each measured
process gets two CPUs and a fresh 64 MiB cgroup. Before launch the driver
requests eviction only on the fixture files. Opening can populate file
pages. Both passes verify the same 20,000 random keys byte for byte.
Open plus 40k sums open and pass times within each process before taking
the median. Process I/O counters exclude reads satisfied by the page cache.

[Raw results](linux.jsonl) from four order-balanced rounds on the shared
host. All 640,000 values matched and all processes finished without OOM.
All cgroups hit their memory ceiling. RSS is measured at the end of the
repeat pass and excludes much of the file cache.

| Arm | Repeat GET/s | Repeat p99 µs | Repeat RSS MiB | Repeat anon KiB | Open + 40k s | Total read MiB |
|---|---:|---:|---:|---:|---:|---:|
| A SQLite | 4,440 | 1,145.8 | 6.58 | 2,512 | 10.487 | 153.0 |
| B 32 KiB, 8 MiB cache | 2,873 | 1,389.9 | 12.38 | 9,038 | 14.870 | 304.2 |
| C 4 KiB, 8 MiB cache | 2,506 | 1,547.4 | 13.08 | 9,824 | 17.370 | 374.0 |
| D 4 KiB, 1 MiB cache | 2,699 | 2,332.1 | 5.81 | 2,444 | 15.317 | 331.1 |

Keep the 32 KiB default. C trailed B on repeated throughput in every
round. D used less process memory than A at the median, but took longer
including open and had higher median p99. Shared-host variability is
substantial. D ranged from 2,421 to 7,559 repeated GET/s. These reads
do not measure concurrent updates, growth, or scan throughput. The Linux
executable predates the directory allocation change, so this comparison
cannot establish its effect on Linux RSS or latency.
