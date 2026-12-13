# Integrated economy point reader under 64 MiB

At ee1cc925 plus the engine and example changes in this commit, the opt-in
reader reduced continuing read volume in all four adjacent pairs. It used
more directory memory. Keep it off by default. This is a single-host
comparison of two inline readers, with substantial timing variation.

| Median | B, ordinary 4 KiB packing | P, economy-point |
|---|---:|---:|
| Blocks | 24,391 | 47,363 |
| Directory KiB | 2,151 | 4,224 |
| Process RSS KiB | 6,152 | 7,546 |
| Open seconds | 1.237 | 1.324 |
| Continuing GET/s | 4,202 | 5,579 |
| Continuing p99 µs | 1,121 | 1,009 |
| Continuing read MiB per 60,000 | 328.63 | 87.92 |
| Guest block requests per continuing GET | 0.684 | 0.372 |
| Continuing process CPU ticks | 182 | 131 |
| Open and 120,000 GETs, seconds | 30.95 | 22.32 |
| Scan seconds excluding open | 0.5326 | 0.5323 |

Read volume fell 73.2% and median throughput rose 32.8%. B spanned
3,742–11,032 GET/s and P spanned 4,949–6,486 GET/s. B won the first
pair and P won the other three. The host was shared. The median rate
change is descriptive and should not be used for capacity planning.
The guest device can merge requests or read ahead. The driver did not
trace whether Linux accepted the optional separate descriptor on each
open. The comparison covers the complete policy including fallback.

All 960,000 point reads and eight million scanned entries passed checks.
No cgroup reported an OOM. The 64 MiB ceiling applies to readers only.
Preparation peaked at 121.6 MiB process RSS and the inline reclaim grew
the store from 101,026,164 to 199,000,268 bytes. This run does not
qualify mixed writes, tenant density, network service or cold wakes.

## Method

One Linux x86-64 host (Atlas), two CPUs, 64 MiB and no swap per reader.
The release example prepared a million 16-byte keys with 64-byte values,
then reclaimed once with inline values. Both setup phases had 768 MiB.
Both arms open the **same** reclaimed data with no retained verified
blocks. B uses the existing 4 KiB probe with ordinary packing. P uses
the new managed point reader with page groups and optional independent
Linux random advice. B is a controlled comparison, not the shipping
32 KiB log-backed default. The combination changes both grouping and
advice. See the [earlier experiment](../2026-12-13-page-groups) for
separate controls, including SQLite.

Each phase runs BPPB then PBBP, one new process per trial. The driver
evicts only fixture files and checks residency on large files before
launch. Open authenticates the checkpoint and reads the covered log,
which can repopulate pages. Each stream verifies 60,000 warmup reads
and 60,000 continuing seeded draws with replacement. Values are ordinal
modulo 251 repeated, so distinct keys can share expected bytes. Scans
check strict ordering, count and the digest of all length-prefixed keys
and values against the prior series. Rates and p99 describe the second
pass. Total time sums open and both passes in each process before taking
medians. Process RSS is sampled after the second pass. Cgroup peak
includes file cache.

## Reproduction

Use a clean export of the commit adding this report on a disposable
Linux host with 4 KiB pages, cgroup v2, Docker and the cached images
specified below and in the existing pages.py. Run as the same UID
that owns the generated files in the container. Use an empty data
directory location. The driver creates data/ and uses a symlink to
give both readers the same store.

```sh
r=benchmarks/results/2026-12-13-integrated-points
cp "$r"/{run,analyze}.py benchmarks/results/2026-12-13-page-groups/pages.py .
image=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
docker run --rm --pull=never --cpus=2 --memory=2500m --memory-swap=2500m \
  -v "$PWD:/lab" -w /lab -e CARGO_INCREMENTAL=0 "$image" \
  cargo build --locked --release --example economy_index_bench -j2
cp target/release/examples/economy_index_bench .
python3 -B run.py > linux.jsonl
python3 -B analyze.py
```
The analyzer pins this run’s binary SHA-256 and guest device 254:0. For a fresh build, verify the new executable digest and device before adjusting these checks in the scratch copy.
