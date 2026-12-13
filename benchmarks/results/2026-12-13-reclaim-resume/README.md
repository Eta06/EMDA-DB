# Resuming grouped value reads after a scattered prefix

Experimental comparison. A uses 8ca68ceb. With 16 consecutive singletons it bypasses the read
window for all remaining keys. B lets the one-byte counter wrap after a
bounded pause, then tries grouping again. The triggering value and the
next 240 entries are copied directly. No key is queued during the pause.
The 64-entry, 40 KiB window, per-value CRCs, read and write admission,
verification and exchange protocol remain unchanged. Short ordered runs
can still fall entirely inside a pause.

## Reclaim elapsed time

Each row reports median milliseconds across four processes per arm, in
ABBABAAB order. The example rounds each observation to 10 ms. It times the
whole embedded reclaim call with grant zero. Setup, open and the separate
verification scan are outside that interval. The input has 250,000 unique
16-byte keys and 64-byte values. Sort the keys, then permute the first N
back into insertion order. Copy the same saved input for each measurement.
This isolates layout effects without changing the logical records.

| Host | N scattered | A ms | B ms | Change |
|---|---:|---:|---:|---:|
| Mac arm64 | 25,000 | 335 | 275 | −17.9% |
| Mac repeat | 25,000 | 335 | 280 | −16.4% |
| Mac arm64 | 250,000 | 375 | 360 | −4.0% |
| Mac repeat | 250,000 | 345 | 350 | +1.4% |
| Mac arm64 | 0 | 295 | 315 | +6.8% |
| Mac repeat | 0 | 270 | 275 | +1.9% |
| Linux | 25,000 | 845 | 740 | −12.4% |
| Linux repeat | 25,000 | 1,795 | 795 | −55.7% |
| Linux | 250,000 | 940 | 2,040 | +117.0% |
| Linux repeat | 250,000 | 1,055 | 3,080 | +191.9% |
| Linux | 0 | 695 | 690 | −0.7% |
| Linux repeat | 0 | 1,700 | 685 | −59.7% |
| Linux isolated | 25,000 | 820 | 765 | −6.7% |
| Linux isolated | 250,000 | 1,010 | 1,025 | +1.5% |
| Linux isolated | 0 | 735 | 730 | −0.7% |

**Keep A in production.** B improved the mixed median on both machines.
On fully scattered Linux input, five of eight B runs in shared cgroups
took over three seconds and none of eight A runs did. With isolated
cgroups both arms had slow outliers on scattered input and split the
eight pairs evenly. On isolated mixed input three B runs exceeded 2.8 s
while every A run took at most 0.90 s. The runs cannot isolate a cause
for the stalls. Slower reclaims extend the service interruption, so
keep B as a patch until that tail risk is understood. All 144 post-copy
scans matched the independently generated digest. No OOM events occurred.

The Linux runs used Atlas x86-64 with two CPUs, 64 MiB and no swap.
Each main series shares one cgroup across setup and every trial. The two
series reached the memory limit with 7,422 and 8,083 memory.max events,
respectively, and no OOM. The additional isolated series uses a new cgroup
per measurement and copies both the log and external checkpoint inside it.
It runs BAABABBAABBABAAB and uses the median of eight samples per arm.
The host page cache stays enabled. Shared host load can vary across runs.

The first Mac A sample took 1.80 s during concurrent compilation. All
eight adjacent mixed-layout comparisons favored B including the repeat
with no compilation. The sorted control stayed on the grouped path in
both builds and showed a small median regression. No general speedup is
established. The Mac had no cgroup limit. Zero I/O and RSS fields on that
host are unavailable measurements.

## Separate TLS availability probe

The shipped 0.9.0 [hour-long run](../2026-12-13-09-shipped/endurance)
recorded 4,070 KV, 4,118 document and 4,211 SQL busy replies. Its 120
admin requests took 21.96 s in total. That report lacks request intervals.

For a new short experiment on B, six loopback clients used the soak
driver with 128 positions per data type during concurrent Rust disk tests
on macOS. Each economy trial issued five reclaims at one-second intervals
plus maintenance time. A busy operation overlaps when its measured client
interval intersects the client interval of an admin reclaim request.
No server-side queue attribution is available. Each trial verified all 384
positions after load and again after clean restart.

| Wait ms | Successful | Busy overlapping | Busy outside | Median reclaim ms | Longest success ms |
|---|---:|---:|---:|---:|---:|
| 0 | 307 | 3,431 | 57 | 1,661 | 633 |
| 250 | 322 | 261 | 60 | 1,801 | 1,014 |
| 250 | 313 | 252 | 58 | 1,909 | 655 |
| 0 | 371 | 3,918 | 59 | 1,840 | 431 |
| Ordinary control | 758 | 0 | 0 | — | 124 |

Every outside refusal was SQL. The 50 ms SQL admission budget is a
possible contributor. The driver sleeps 10 ms per refusal and never
resubmits that operation. Waiting changes the number of attempts. The
trials had variable background I/O and no memory cap. This measures
overlap under contention only. It cannot establish the cause of earlier
refusals or the effect of B versus A on availability. Waiting stays opt-in.

### Repeat after the Rust tests finished

Same executable, no concurrent test suite. The host was still shared.

| Wait ms | Successful | Busy overlapping | Busy outside | Median reclaim ms | Longest success ms |
|---|---:|---:|---:|---:|---:|
| 0 | 2,382 | 337 | 1 | 163 | 88 |
| 250 | 2,424 | 11 | 2 | 179 | 238 |
| 250 | 2,416 | 11 | 4 | 159 | 220 |
| 0 | 2,393 | 342 | 0 | 177 | 74 |
| Ordinary control | 3,485 | 0 | 0 | — | 32 |

All 28 refusals with waiting enabled were SQL. None of the admin
requests in that repeat took longer than 225 ms. A follower can exhaust
SQL admission while the first statement waits for storage. Measure
queue-specific refusals before changing those limits.

## Reproduction

From the repository root, with a new scratch directory on a Docker host
with the pinned Rust image cached, run the following. Cargo needs registry
access in the build container. The test container uses loopback only.

```sh
r=benchmarks/results/2026-12-13-reclaim-resume
work=$(mktemp -d)
git archive 8ca68ceb Cargo.toml Cargo.lock src examples tests/fixtures | tar -xf - -C "$work"
cp "$work/src/store/compact_stream.rs" "$work/A.rs"
(cd "$work" && patch -p1 < "$OLDPWD/$r/candidate.patch")
cp "$work/src/store/compact_stream.rs" "$work/B.rs"
cp "$r/run.sh" "$r/linux.sh" "$r/repeat.sh" "$r/isolated.sh" "$work/"
(cd "$work" && patch -p1 < "$OLDPWD/$r/fixture.patch" && sh linux.sh > linux.txt)
(cd "$work" && sh repeat.sh > linux-repeat.txt && sh isolated.sh > isolated.txt 2> isolated-control.txt)
python3 "$r/check.py" "$work/linux.txt" "$work/linux-repeat.txt" "$work/isolated.txt"
```

For macOS apply the same fixture patch. Build each arm with
`cargo build --locked --release --example economy_index_bench` after
copying its A.rs or B.rs to src/store/compact_stream.rs. Put the two
executables named A and B in a fresh directory and run run.sh there.
The hashes in mac.sha256 cover the executables and both source variants.
The TLS probe used an equivalent test-only edit that seeds the Rust unit
test via a single batch. Unit tests are excluded from server builds.
The checker independently generates the sorted key/value digest and checks every pre- and post-reclaim scan.

```sh
python3 "$r/check.py" "$r/mac.txt" "$r/mac-repeat.txt" "$r/linux.txt" "$r/linux-repeat.txt" "$r/isolated.txt"
cd "$work"
cargo build --locked --release --features server,packed-sql --bin emda-server
cd "$OLDPWD"
EMDA_SERVER="$work/target/release/emda-server" PYTHONPATH=.:sdk/python \
  python3.15 -B "$r/overlap.py" > "$work/overlap.jsonl"
PYTHONPATH=. python3.15 -B "$r/overlap_summary.py" "$work/overlap.jsonl"
```

For concurrent disk load the original probe ran during
`cargo test --locked --lib --features server,packed-sql`. Concurrent
scheduling and the exact storage pressure are not reproducible.
