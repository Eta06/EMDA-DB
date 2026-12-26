# Verified block cache experiment

[Results](README.md) · [Reproduce](#reproduce)

## What changed

A verified block used to carry a recency counter. Promoting a block
required removing one entry and inserting another in an ordered tree.
The same hash table that owns the verified bytes now stores older and newer
neighbors. A hit on the newest block leaves the links alone. Other hits
change a bounded number of links under the existing mutex. The identifiers
are one-based directory positions so rehashing cannot invalidate them.

Each optional link occupies four bytes. The cache itself is aligned to
64 bytes to reduce contention with the rest of the checkpoint index.
This applies once per index, including when the block cache is disabled.
It adds no padding per cached block. Hardware cache lines vary in size.
The trials do not establish a specific cache-coherence mechanism.

The byte limit still applies to cached block contents. The limit check
under the mutex, logical read charge, SHA-256 on a block fill and CRC on a
log read remain in place. An evicted block stays alive while a reader holds
a reference. No persisted format or public API changed.

## Method

Compare `ffd23484` to `cfd5fd81fcd3`. The only change to production
behavior between the measured builds was in the verified-block cache.
The separate fix to the online compaction report came after these runs.
The benchmark uses embedded reads with no compaction or writes. The two builds
used default features, release optimization and Rust 1.100.0. The
[example](../../../examples/economy_index_bench.rs) and lockfile were identical.

Both systems ran on one Apple M6 with 16 GiB of RAM on AC power. The macOS
27.0 build ran natively. Ubuntu 26.10 ran in a local ARM64 VM with four vCPUs,
about 6 GiB of RAM, 4 KiB pages and ext4. These are two environments on
one shared machine. Host scheduling, filesystem caching and virtualization
affect the results. We ran the two environments sequentially with our
other tests and builds stopped. No device-level or remote-server comparison
is implied.

Each cell used six ABBA cycles with a fresh process per letter. A denotes
the baseline. The 12 adjacent comparisons alternate AB and BA. Tables use
the median of 12 observations for each build. Changes are ratios of those
medians. Each p99 is computed within one process before taking the median.
The [decision criteria](criteria.txt) were set before the reported trials.
The exploratory trials were separate. The macOS reader confirmation
repeated all six reader configurations on the same fixture, using the same
executables. It has its own medians.

### Shared fixture and separate workloads

The embedded economy store held 500,000 keys, 16 bytes each, with
64-byte log-backed values, 32 KiB checkpoint blocks and no delta runs or
overlay. The same fixture was used across builds on each system. The
benchmark checked every value within the throughput interval.

- [Cache sweep](pair.py) measures 20,000 GETs per phase. A warm-up over the full
  key space precedes the same seeded sequence (`wide`), followed by requests
  among the first 64 keys (`hot`). A single process keeps the store open
  across the three phases. Latency covers the GET itself. Cache hits and
  misses count block accesses. Disabling the cache also disables its counters.
- [Reader probe](hot_readers.rs) preloads keys from evenly spaced bands of
  the encoded key space. A separate shuffle per reader cycles over 1, 64 or
  192 distinct blocks. One or four readers each make 200,000 requests after
  a barrier. Throughput spans the first start to the last finish. The
  GET latency sample covers every 127th operation, staggered across readers.
  Each run has 1,575 samples with one reader or 6,300 with four readers.
- [Allocation probe](allocation.rs) counts successful allocation calls,
  requested bytes and changes in live allocations in a separate process.
  It cycles through the first 1, 64 or 192 numbered keys after loading the
  corresponding blocks. This uses a different order and no maintenance
  worker. The counters include the returned value buffer. The probe records
  live bytes added at open and then the growth above the block contents
  after loading the working set. Net savings add both changes together.
  The probe counts sizes requested from Rust's global allocator. It cannot
  measure process RSS or the allocator's own per-allocation overhead.
- The Linux memory control uses 1,000,000 keys and the default cache.
  Before each open, `fincore` confirmed zero resident pages of the fixture
  log and checkpoint in the guest. Guest eviction cannot establish a cold
  physical device. Opening precedes timing and can warm both files. The
  measured phases retain the same order as the cache sweep. Each process
  ran in a new cgroup v2 scope with `memory.max=67108864` and
  `memory.swap.max=0`.

The raw process CPU and wall times include startup, checking and output.
The cgroup run also includes its launcher. They are separate from GET
timings. No throughput figure measures writes, TLS, scans or a full server.

## Reproduce

Run `shasum -a 256 -c SHA256SUMS` here to verify the archive and
`python3 -B report.py` to check trial order, recorded executable hashes,
workloads, cache counters and Linux cgroup settings. The report prints
throughput, p99 and CPU medians and paired counts. It exits with an error
if the workload changed, a required gain is missing or a regression needs
review. `python3 -B check_report.py` checks the decision rules on synthetic
pairs, including cases in which the medians hide nine large losses.
[Executable digests](binaries.sha256) and
[Linux](linux-fixtures.sha256) and [macOS](mac-fixtures.sha256) fixture
digests identify the local inputs. Each host checked the files before
and after timing. The binaries and stores are excluded. Fresh builds and
stores can have different digests.

For a fresh run, start at this directory in a clone with both commits.
Use a new, local, disk-backed work directory. The selection embeds an
absolute path, so both arms on a given system must open the same fixture
in place. These commands use Bash, Python 3.11+ and the same host Rust
toolchain for Cargo and both probes. Build each revision in a separate
target directory. The helper accepts the traditional Cargo layout and
the per-crate output directories in Rust 1.100.

```bash
set -euo pipefail
tools=$PWD
repo=$(git rev-parse --show-toplevel)
work=$(mktemp -d "${TMPDIR:-/var/tmp}/cache-run.XXXXXXXX")
echo "$work"
unset EMDA_BENCH_BLOCK_CACHE_BYTES EMDA_PROBE_CHECKPOINT_BLOCK_BYTES
export CARGO_INCREMENTAL=0
for arm in base candidate; do
    rev=ffd23484
    if [[ $arm == candidate ]]; then rev=cfd5fd81fcd3; fi
    src="$work/source-$arm"
    mkdir "$src"
    git -C "$repo" archive "$rev" Cargo.toml Cargo.lock src examples tests/fixtures |
        tar -C "$src" -xf -
    (cd "$src" && CARGO_TARGET_DIR="$work/target-$arm" \
        cargo build --locked --release --example economy_index_bench)
    sh "$tools/build-probes.sh" "$work/target-$arm" "$work/$arm" > "$work/$arm.sha256"
done

cd "$work"
mkdir fixture
base/bench economy fixture 500000 prepare
python3 "$tools/pair.py" base/bench candidate/bench fixture --cycles 6 > cache.jsonl
python3 "$tools/hot_pair.py" base/hot_readers candidate/hot_readers fixture \
    --cycles 6 --reads 200000 > hot.jsonl
for arm in base candidate; do
    for count in 1 64 192; do
        printf '%s ' "$arm"
        "$arm/allocation" fixture "$count"
    done
done > allocation.txt
```

To repeat the macOS reader confirmation, run the same
`hot_pair.py` command again with output redirected to `hot-confirm.jsonl`.

On Linux, keep the same shell and use a user systemd session with cgroup v2
memory and swap controllers and `fincore` from util-linux. Prepare outside the
scope. Only the two named fixture files receive eviction advice. No system
cache drop is needed.

```bash
mkdir million
base/bench economy million 1000000 prepare
python3 "$tools/pair.py" base/bench candidate/bench million --cycles 6 \
    --limits 8388608 --keys 1000000 --cold-64m > linux-64m.jsonl
```

To run the report on new data, collect both hosts' outputs in a new
directory. Prefix `cache.jsonl`, `hot.jsonl` and `allocation.txt` with
`linux-` or `mac-`. Keep `linux-64m.jsonl` and name the additional reader
series `mac-hot-confirm.jsonl`. For each host, copy the four digests from
each build log into a new `binaries.sha256`, using the names shown in
[this manifest](binaries.sha256). Run `python3 "$tools/report.py" DIRECTORY`
on the combined files. Record the fixture digests separately before and
after the comparison. A different absolute path can affect both open
allocation counts by the same amount.
