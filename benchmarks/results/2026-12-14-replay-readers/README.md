# Economy reads during synchronous delta publication

Allow reads of the last committed view while a writer verifies the log.
A three-key request deliberately issued at the start of replay took a
median 145.42 ms with exclusive state held (A) versus 0.39 ms with
state released during replay (B). All 12 pairs improved. The ranges
were 137.01–214.39 ms and 0.27–0.68 ms respectively.

This addresses a collision between readers and publication. The writer
gate still excludes other writes and selection changes. File staging and
manifest publication still require exclusive state. The triggering write
still took about 145 ms. A reader arriving later can encounter a different
delay. No general read throughput or write latency claim follows.

| Measurement | A median | B median | Median paired change | B lower |
|---|---:|---:|---:|---:|
| Concurrent read ms | 145.416 | 0.385 | −99.73% | 12/12 |
| Read start after write start ms | 1.613 | 1.565 | −2.38% | 6/12 |
| Triggering write ms | 148.20 | 144.53 | −6.32% | 7/12 |
| Write p99 ms | 3.17 | 3.32 | −2.56% | 6/12 |
| Loop keys/s | 7,914 | 7,509 | −1.92% | 6/12 |
| Peak server RSS MiB | 11.75 | 11.76 | −0.03% | 6/12 |

Paired changes are medians of 100 × (B/A − 1). Independent medians may
move in the opposite direction. The loop rate includes the second TLS
connection, its preflight, the concurrent request and a post-ACK read.
Write p99 is nearest rank over 1,024 requests per process.

## Method

One instrumented release build on shared Linux x86-64, 64 MiB including
the driver, CPUs 2 and 3, no swap. Each arm uses a fresh project. One
persistent TLS session inserts a warmup key, then 1,024 groups of 16
ordered new keys with 4 KiB values. A second session is opened and
warmed immediately before request 1,017, which triggers publication.
A pilot leaving that session idle during the entire fill saw EOF on
the read. The timed series uses the same revised schedule in both arms.

A server stderr marker just before replay starts the reader thread's
timed kv_get_many call. The request checks the previous group's last
value, the current group's first key and the warmup value. The reader
may observe either committed state. In all 24 trials it finished before
the writer received its ACK, saw the earlier values and did not see the
new key. After the ACK the new value matched. A clean restart checked
all 393,216 grouped values and all warmup keys. There were no reported
OOM or worker failures. These are process restarts, not power cuts.

## Reproduce

Use this directory's source revision on a Linux host with cgroup v2,
the pinned Docker images and disk-backed scratch space. The probe patch
changes only the lock release switch and the marker. It is applied to a
private export. The production build has neither. The archived input
hashes identify the two instrumented sources.

```sh
set -eu
e="$PWD/benchmarks/results/2026-12-14-replay-readers"
work=$(mktemp -d /var/tmp/emda-readers.XXXXXXXX)
git archive HEAD Cargo.lock Cargo.toml src examples tests/fixtures scripts sdk/python deploy/harbor | tar xf - -C "$work"
cp "$e/../2026-12-14-delta-publish/build.sh" "$e/"*.sh "$e/"*.py "$work/"
cd "$work"
gzip -dc "$e/probe.patch.gz" | git apply -
sh build.sh
bash driver.sh "$work"
sha256sum -c SHA256SUMS inputs.sha256
python3 -B review.py
```

For offline review run `python3 -B review.py` in this directory.
