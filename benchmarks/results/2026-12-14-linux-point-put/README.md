# Python PUT costs on a Linux ARM64 guest

The direct encoder reduced client CPU at 64 KiB by about 34% on both
profiles. At that size median latency fell about 10% and all six trials
per profile used less client CPU. At 1 KiB the ordinary p99 still needs
monitoring. The previous [macOS increase](../2026-12-14-python-put-control/)
was smaller here, with mixed signs between trials.

## Two sessions

A is the Python SDK at `85088ae6`. B is `79b0983d`. One client process
alternates two persistent hybrid TLS sessions, reversing the first writer
after every pair. Each inserts distinct keys and values. Figures are
medians of six runs, each with 512 timed PUTs per cell per SDK. CPU is
the per-run mean process time per PUT in µs. Latencies are in ms.
Wins count runs where B was lower on each metric.

| Profile | Bytes | CPU A/B | p50 A/B | p99 A/B | CPU/p50/p99 wins |
|---|---:|---:|---:|---:|---:|
| ordinary | 64 | 19.097/19.013 | 0.174/0.172 | 0.248/0.238 | 3/4/4 |
| ordinary | 1024 | 20.006/19.675 | 0.179/0.178 | 0.229/0.240 | 6/5/3 |
| ordinary | 16384 | 39.302/30.889 | 0.247/0.236 | 0.428/0.378 | 6/6/5 |
| ordinary | 65536 | 95.578/62.605 | 0.320/0.287 | 0.522/0.467 | 6/6/6 |
| economy | 64 | 18.383/18.307 | 0.170/0.167 | 0.240/0.222 | 3/3/5 |
| economy | 1024 | 19.678/19.280 | 0.180/0.179 | 0.242/0.236 | 6/5/3 |
| economy | 16384 | 39.177/30.830 | 0.243/0.234 | 0.401/0.375 | 6/6/5 |
| economy | 65536 | 95.367/62.621 | 0.329/0.295 | 0.519/0.473 | 6/6/5 |

Each run used fresh storage, ordinary first, with increasing sizes.
The first run preceded the SDK tests and five more followed them.
The [encoder screen](encode.json) produced the same frame digests as
[macOS](../2026-12-14-python-point-put/). Median CPU to prepare 64 KiB
fell from 46.63 to 5.89 µs in isolation. The Python allocation peak
fell from 393,882 to 262,859 bytes. The screen excludes I/O.

## Three sessions with a duplicate SDK

Six more launches repeated the [control design](../2026-12-14-python-put-control/).
For ordinary 1 KiB writes, p99 rose in four of six launches. The paired
median difference was +3 µs, compared with +122 µs on macOS. The median
absolute gap between identical SDK sessions was 8 µs here. For economy
the paired median was −1 µs with a 16 µs median absolute control gap.
These samples give no firm tail ordering.

All 95,184 writes across the two live series, including warmups,
matched after clean restarts. No unknown result occurred in these
launches. The [original interrupted trial](../2026-12-14-python-put-control/)
remains unexplained. The complete SDK suite passed 73 tests including
the idle and lost-reply checks. The first test export omitted deploy/harbor
and three tests could not import route. The rerun included that directory.
The observer and power-cut capture/evidence suites passed all 44 tests.
No physical power loss was attempted.

## Environment and limits

Disposable Lima VM on macOS, Linux 7.3.0-10-generic aarch64, 4 vCPUs,
6 GiB RAM, virtual ext4 disk under /var/tmp, Python 3.15.2 with OpenSSL
3.5.9, rustc 1.100.0. The unsigned server was built at `568c4749` with
SHA-256 `57b2cbc3d38586a4caeef30dfd532b4e8ff9013b5cfc74e3a2c957f80fbdd5b4`.
Guest sync timing depends on the hypervisor and host cache. Recheck
on the physical deployment and signed candidate before extrapolating.

## Replay

Here run `sha256sum -c SHA256SUMS` and `python3.15 -B review.py` for
offline review. The reviewer also needs the sibling control reviewer
and original macOS frame digests. For fresh tests use a clean checkout
at `568c4749`, a local Python 3.15 with hybrid TLS and a private Linux
disk-backed scratch directory.

```sh
set -eu
CARGO_INCREMENTAL=0 cargo build --release --locked --features server,packed-sql --bin emda-server
export EMDA_SERVER="$PWD/target/release/emda-server"
export PYTHONPATH="$PWD/scripts:$PWD/benchmarks/results/2026-12-12-payload"
out=$(mktemp -d /var/tmp/emda-python.XXXXXXXX)
mkdir "$out/work" "$out/repeats"
export TMPDIR="$out/work"
cp benchmarks/results/2026-12-14-python-put-control/control.py "$out/"
cp benchmarks/results/2026-12-14-python-point-put/encode.py "$out/"
cp benchmarks/results/2026-12-14-python-point-put/interleave.py "$out/"
git show 85088ae6:sdk/python/emda_db.py > "$out/A.py"
cp sdk/python/emda_db.py "$out/B.py"
(
  cd "$out"
  for arm in A B; do
    mkdir -p "$arm/sdk/python"
    cp "$arm.py" "$arm/sdk/python/emda_db.py"
    ln -s "$EMDA_SERVER" "$arm/server"
  done
  python3.15 -B control.py > control.jsonl
  python3.15 -B encode.py > encode.json
  python3.15 -B interleave.py > paired.json
  gzip -n control.jsonl paired.json
)
(cd sdk/python && python3.15 -B -m unittest -v)
python3.15 -B -m unittest -v scripts.tests.test_power_cut_evidence \
    scripts.tests.test_power_cut_capture scripts.tests.test_durability_observer
cd "$out"
for n in 2 3 4 5 6; do
  python3.15 -B interleave.py > "repeats/$n.json"
  gzip -n "repeats/$n.json"
done
```

## Companion regression tests

[Selected test output](tests.log) includes the Python totals and 52
passing Rust integration tests on the same guest after the benchmark.
The test build produced its own server executable with SHA-256
`1a05bc41153ce07abbc37b18bbfeacf102bd2c80f1ed26c886c41fe7410d7e52`.
It covered the V2/V3 commit crash matrix, metadata witness errors, mixed
store, archive, shard and packed SQL fixtures, economy SIGKILL and
reclaim, and a remote session. From the same checkout with TMPDIR set
as above, run

```sh
CARGO_INCREMENTAL=0 cargo test --release --locked --features server,packed-sql \
    --test mixed_v3_fixture --test mixed_v09_fixture --test optional_v09_fixture \
    --test archive_v09_fixture --test rc_durability --test metadata_witness \
    --test commit_crash_matrix --test remote_session
```
