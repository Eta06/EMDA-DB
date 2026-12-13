# Point reads and concurrent writes through the TLS service

At 64 MiB the shorter guard lowered four-reader PUT p99 by 20.5%
and 19.0% in two series. It improved this metric in all eight adjacent
pairs. At 256 MiB the four-reader PUT p99 was higher in seven of eight
pairs, by 4.5% and 0.4% at the median. Keep the change for reduced writer
waits under pressure. Investigate the slowest reads and the larger-memory
case before claiming a general speedup.

Across 48 trials, 432,000 timed GETs and 28,800 acknowledged writes
checked on restart all matched. Of the 28,800 timed PUT calls, 28,797
intersected a GET call. The shutdown counters matched the acknowledgements.
There were no OOM events, but both series failed the strict memory check.

## First series

Median GET and PUT p99 in milliseconds, wall time in seconds. Each cell
shows A → B. Lower is better. Each row uses its own fixed request count.

| Readers | Server limit | GET p99 | PUT p99 | Wall |
|---:|---:|---:|---:|---:|
| 4 | 64 MiB | 0.896 → 0.907 | 3.390 → 2.694 | 1.508 → 1.531 |
| 4 | 256 MiB | 0.451 → 0.548 | 2.146 → 2.243 | 0.954 → 1.022 |
| 1 | 64 MiB | 0.715 → 0.658 | 2.596 → 1.733 | 1.157 → 1.022 |
| 1 | 256 MiB | 0.497 → 0.386 | 2.363 → 2.458 | 0.940 → 0.884 |

At 64 MiB the writer p99 fell in every pair at both reader counts.
With four readers the median of the slowest GET per process rose from
3.74 to 6.20 ms. At 256 MiB the single reader finished sooner, while
four readers took longer in every pair. CPU time through the load phase
in the latter case increased from 1.618 to 1.684 seconds. Storage reads
including startup were 128.76 MiB for both arms.

The **strict memory check failed**. In the first 64 MiB cell, trial 3
(zero-based, A) reported a cgroup peak of 67,117,056 bytes, 8,192 above
the configured maximum. We kept that trial. The default analyzer rejects
the series. Use `--report-overages` to print each violation and inspect
the timing results separately. There is no claim of a strict peak bound.

## Reverse order

We repeated both four-reader cells in two BAAB cycles at 256 MiB first,
then 64 MiB. Both arms were slower than in the first series. The first
series' 21.5% increase in GET p99 at 256 MiB narrowed to 1.6%. At 64 MiB
the median per-process maximum GET rose from 7.42 to 17.25 ms even though
GET p99 declined. These tails warrant a longer test under controlled load.
In trial 0 at 64 MiB, B peaked at 67,112,960 bytes, 4,096 over the limit.

| Readers | Server limit | GET p99 | PUT p99 | Wall |
|---:|---:|---:|---:|---:|
| 4 | 256 MiB | 0.675 → 0.686 | 2.723 → 2.734 | 1.141 → 1.158 |
| 4 | 64 MiB | 1.112 → 1.042 | 3.610 → 2.925 | 1.700 → 1.636 |

## What changed

A is c4c817ba. B uses the production code from 4bc78082. Only
`src/checkpoint_store.rs` changed in the runtime sources. The extra
test file is not compiled into either binary. The Linux builds use
`server,packed-sql`, locked dependencies and the same release toolchain.
Neither server has measurement code. The setup binary `seed` was built
alongside the example, which can also enable development dependency features.
We used it for setup and an untimed smoke check only. Both timed arms
were built with the server target alone. The recorded builds ran A in a
separate container with its own target directory. The reproduction script
uses the same commands sequentially to reuse dependencies. The example used to seed both arms
has a small [fixture change](fixture.py) for real service keys and values
that encode the ordinal.

The [embedded experiment](../2026-12-13-point-concurrency) found shorter
write waits under memory pressure and an increase in median writer p99
at 256 MiB. These measurements use the bounded server read path. In B
the state lock protects key resolution and size admission. The stored
payload is fetched and checksummed after the state lock is released.
The direct read permit stays live until completion.

## Workload and scope

- Shared Linux x86-64 host, two CPUs per server, cgroup v2, no swap.
  A separate client container shares only the server network namespace
  (loopback, no external network). The client is outside the server CPU
  and memory limits. Each process has a Python 3.15.3 SDK session over
  TLS 1.3 with X25519MLKEM768 and TLS_AES_256_GCM_SHA384.
- One economy project with the default cache, no inline values and a
  1 GiB disk quota. One million 15-digit ASCII keys, 16 bytes with the
  internal KV prefix, and 64-byte values. The setup example prepares
  and reclaims once at 768 MiB. The original selection references
  `/data/store`. A plain copy to the service path failed preflight with
  `unavailable`. Copying only the three log files without extended
  attributes also failed because it dropped the Linux V3 commit witness.
  The final setup preserves metadata and runs `rebuild-economy-data`
  once at the service path at 768 MiB. Each trial uses a private copy with
  zero resident pages in large store files before server launch.
  Startup and preflight reads can repopulate these pages.
- A new server for each trial. Preflight verifies four original values
  and an empty receipt prefix. The timed portion starts after connection,
  storage wake and an initial read on each session. In each of 600 rounds,
  one or four readers each issue five seeded GETs and a single writer
  waits 80 µs before inserting a distinct receipt. The start barrier
  encourages overlap but does not control scheduling. GETs check exact
  bytes. There are no retries. Separate same-key race tests exercise
  the ordinary and economy profiles outside these timings. Both builds
  passed all five [conditional KV tests](../../../sdk/python/test_conditional_kv.py)
  in isolated Linux containers. The same-key test permits either serial
  order and requires fresh reads after the writer receives its ACK.
- Latencies include SDK framing, loopback TLS and server execution.
  They exclude job preparation, the barrier, the deliberate writer
  delay and model comparisons. Wall time includes barriers, delays
  and comparisons. Each trial uses nearest-rank percentiles with all
  reader samples pooled. Results compare medians across four processes
  per arm in two ABBA cycles. Pairing follows adjacent AB and BA trials.
- Each successful trial requires clean shutdown, matching group commit
  counters, then another process reopening the project and reading back
  all 600 receipts and four base values. The restart is untimed. Server
  memory and CPU counters are captured after the client exits, before
  shutdown, and include startup. They exclude the client. Cgroup peak
  memory includes file cache. Process high-water RSS is sampled from
  VmHWM.
- This is a closed-loop local test on one host. It does not exercise
  remote network delay, Harbor, multiple writers, saturated queues or
  power loss. Small tail differences can reflect host scheduling.

## Offline rebuild at 64 MiB

[Four checks](rebuild.json) used the B binary on private copies of the
same one-million-key V3 fixture. A byte-only copy dropped the
`user.db.commit.v3` extended attribute. Rebuild rejected that copy with
the missing or invalid metadata witness diagnostic and exit code 1,
without changing the three file contents or publishing a checkpoint.

Three metadata-preserving trials produced identical SHA-256 digests
for both the base checkpoint and selection compared with the 768 MiB
setup rebuild. The three input file digests and the log witness stayed
unchanged. All three cgroups peaked at exactly 64 MiB with no swap or
OOM. The memory controller recorded 1,477–1,529 max events per trial.
Container wall times were 8.75, 5.44 and 8.52 seconds. A separate
compilation shared the host, so these timings are descriptive only.

This exercises the offline rebuild step on a reclaimed log containing
one live version per key. It does not measure decryption, a long
history of overwrites or the peak for an arbitrary workload. Use the
[encrypted backup and restore procedure](../../../deploy/harbor/README.md#restore-economy-data-from-an-encrypted-backup)
to move user data.

## Archived data

Use the following commands in this directory. Each report records the
digest of its actual server binary. The server checksums here are for
the Linux comparison builds only.

```bash
a=128cba081589fb69c1270af2ad8489c35a10cf6f6f5d025fa945bd4a3fd7b828
b=c2b4151eedf7129f15c7dcb85b15dd00e27fa2f594552d3f3d545309d7395fcd
python3 -B analyze.py --report-overages results.jsonl.gz "$a" "$b"
python3 -B analyze.py --report-overages --repeat repeat.jsonl.gz "$a" "$b"
python3 -B -m unittest test_analyze
```

## Reproduction

Use a private disposable directory on a Linux disk with cgroup v2,
systemd Docker, OpenSSL, Python and the images pinned by the scripts
already cached. Run as the owner of container-created files. The build
downloads locked dependencies. From the repository root run

```bash
set -eu
r=benchmarks/results/2026-12-13-tls-point-concurrency
lab=$(mktemp -d /var/tmp/emda-tls.XXXXXXXX)
git archive c4c817ba Cargo.toml Cargo.lock src examples tests/fixtures sdk/python/emda_db.py | tar xf - -C "$lab"
git show 4bc78082:src/checkpoint_store.rs > "$lab/new.rs"
cp "$r"/*.py "$r"/*.sh "$lab/"
cp benchmarks/results/2026-12-13-page-groups/pages.py sdk/python/test_conditional_kv.py "$lab/"
cd "$lab"
python3 -B fixture.py
sh build.sh
sh tests.sh
python3 -B run.py prepare
python3 -B run.py stage
python3 -B run.py smoke > smoke.jsonl
python3 -B rebuild.py > rebuild.json
python3 -B run.py run > results.jsonl
python3 -B repeat.py > repeat.jsonl
python3 -B analyze.py --repeat repeat.jsonl "$(sha256sum A | cut -d' ' -f1)" "$(sha256sum B | cut -d' ' -f1)"
python3 -B analyze.py results.jsonl "$(sha256sum A | cut -d' ' -f1)" "$(sha256sum B | cut -d' ' -f1)"
```
