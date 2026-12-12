# Full KV scans before and after reclaim

On Atlas Linux at 18731f9d, a key-ordered rewrite reduced median scan reads
from 3,348 to 118 MiB. The first reclaim blocked the store for about four
minutes. The fixture has a million 16-byte keys and 64-byte values. Keys
were inserted in a different order from the scan. Full scans use pages of
1,024 entries, include SHA-256 computation and exclude opening time.

| State | Scan (s) | Scan reads (MiB) | Open (s) | Peak RSS (MiB) |
|---|---:|---:|---:|---:|
| Loaded | 39.112 | 3347.7 | 0.634 | 11.6 |
| Reclaimed | 0.550 | 117.9 | 0.576 | 11.9 |
| 1% overwritten | 0.630 | 119.6 | 0.611 | 12.9 |
| 10% overwritten, cumulative | 1.133 | 129.7 | 0.895 | 12.4 |
| Reclaimed again | 0.451 | 117.9 | 0.371 | 12.0 |

Each cell is the median of three fresh processes. Each scan matched a
separate Python model of all keys and values. No OOM or worker errors.
Overwrites use deterministic distinct keys in batches of 1,000.
Reclaim took 245.96 and 5.88 seconds inside the benchmark respectively,
with different input layouts. The first run overlapped a release build
on the shared host. Use the I/O counts to interpret the timing difference.
This does not establish a break-even point for automatic maintenance.

The driver requests eviction of the fixture files before measured phases.
Opening verifies the prefix and can populate the cache again. Docker limits
each measured process to two CPUs and 64 MiB, no swap. Preparation and
the independent model run outside the memory cap. There is no TLS traffic.
The benchmark's initial checkpoint files outside the store remain on disk.
See [raw reports](results.jsonl) for file sizes, load and cgroup counters.

From the repository root on a disposable Linux Docker host, run

```sh
lab=$(mktemp -d /var/tmp/emda-scanloc-XXXXXXXX)
rev=$(git rev-parse 18731f9d^{commit})
git archive "$rev" Cargo.lock Cargo.toml src examples > "$lab/src.tar"
cp benchmarks/results/2026-12-12-scan-locality/scan_locality_probe.rs "$lab/"
python3 -I scripts/benchmarks/economy_scan_locality.py run "$lab" "$rev"
python3 scripts/benchmarks/economy_scan_locality.py check benchmarks/results/2026-12-12-scan-locality/results.jsonl
```

Retain the results before removing the scratch directory. The benchmark
uses mutable image tags. The recorded binary hashes identify this build.

## Bounded Linux read-ahead during the first reclaim

The [paired run](paired.log) used the baseline at 18731f9d and the same
source with the Linux reclaim read-ahead change in compact_stream.rs.
[Runner](paired.py) expects an isolated emda-scanloc-* lab with the two
economy_index_bench builds in bin/baseline and bin/hints, plus
bin/scan_locality_probe. Each trial starts from a new fixture prepared
without a memory cap. Each measured phase uses two CPUs, 64 MiB and no
swap. Only fixture files receive a cache eviction hint before each phase.

| Order | Reclaim seconds | Physical reads MiB | Reclaim peak RSS MiB | Post-reclaim scan seconds |
| --- | ---: | ---: | ---: | ---: |
| Hints | 36.55 | 3996.2 | 12.4 | 0.4515 |
| Baseline | 342.00 | 4703.3 | 12.3 | 0.5594 |
| Baseline | 330.02 | 4681.4 | 12.4 | 0.5164 |
| Hints | 36.42 | 4001.4 | 12.3 | 0.6325 |

Every scan matched the reference SHA-256 over one million entries. No OOM
events occurred. With up to 32 queued locations the kernel can overlap
scattered reads. Each value is still read and checked in key order.
Two pairs on a shared host with overlapping builds do not establish a
general speedup. Reclaim still blocks the project, reads about 4 GiB
and needs space for both generations. No change to point reads was tested.
