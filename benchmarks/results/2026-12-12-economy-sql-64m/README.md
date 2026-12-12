# Economy SQL, documents and KV under 64 MiB

Two runs on AtlasServer (Linux x86_64, kernel 6.12.118, 8 CPUs) passed every
harness check. This is an acceptance of the source snapshots below under this
workload. **It does not cover the current HEAD and it is not a production
acceptance.**

## Sharing an admitted wake

At `73846813` the [same drill](shared-wake/report.json) started from a
clean [source snapshot](shared-wake/source.sha256) that remained unchanged.
All nine simultaneous reads (three each of SQL, KV and documents) succeeded
after idle shutdown, graceful restart and SIGKILL restart. Burst durations
were 27, 33 and 31 ms respectively. All 77,468 writes in the write phase
were acknowledged with zero refusals or unknowns. Peak server memory was
50.16 MiB. No mismatches or OOM events occurred. Reclaim remains blocking.
The 100 ms wake-sharing cap can still expire with a larger dataset.

## Bounded transaction admission follow-up

The [queued run](queued/report.json) used a clean source snapshot of
`fbaa4d27` with the same 64 MiB/no-swap setup. The harness records
[source hashes](queued/source.sha256). The checkout changed after the
archive was copied. This run excludes the later Harbor session and shared
wake changes.

The write phase acknowledged all 77,468 operations with no refusals,
unknowns or mismatches. The first two snapshots refused 274 and 263 writes.
Peak server memory was 49.61 MiB. Grant-zero reclaim took 0.364 s and
reduced the generation from 34,331,313 to 9,827,353 bytes. No OOM events
occurred. This is one follow-up, and other source changes separate the runs.

Requests could still get `busy` during reclaim or a cold open. One of nine
simultaneous reads succeeded after idle close, one after graceful restart,
and three after the process kill. The baseline discussion below describes
the first two runs only.

## Source tested

The working tree was being edited and committed during both runs. Each run
packaged one snapshot, and `source.sha256` lists every file in it.

| | [first run](report.json) | [recheck](recheck/report.json) |
| --- | --- | --- |
| base commit | `14705dac` | `869e70bc` |
| uncommitted | `delta_reclaim/tests.rs` | `compact_exchange.rs`, `delta_reclaim.rs`, `delta_reclaim/tests.rs` |
| source tree SHA-256 | `252ccfb2…0aab` | `503150bb…6df4` |
| server binary SHA-256 | `6bf9df81…` | `030f954a…` |

Uncommitted paths are under `src/checkpoint_store/`. Each report has their
digests in `modified_file_sha256`.

HEAD was `18731f9d` after the recheck. Compared with the recheck snapshot it
differs in `Cargo.toml`, `Cargo.lock`, `sdk/python/pyproject.toml`,
`src/checkpoint_store/delta_reclaim.rs` and its tests. Those versions were
**not tested here**.

## Setup

```sh
python3 scripts/benchmarks/economy_sql_acceptance.py remote \
  --ssh HOST --out benchmarks/results/<name>
```

The harness builds `emda-server` (release, rustc 1.100.0) and runs it over TLS in
a container with 64 MiB, no swap, two CPUs and `MALLOC_ARENA_MAX=2`. One
project has `economy_sql` and `economy_documents`, a 64 MiB data quota and a
2 s idle timeout. A separate Python SDK container drives it.

- 12,000 documents and 12,000 KV keys, then two update rounds and deletes.
- SQL tables of 128 wide rows (12 text columns of 500 bytes), 32, 256 and 600
  rows. Document ids, KV keys and rows of the SQL `items` table share names,
  and the collection is also called `items`.
- Bulk loads ran one dataset at a time. Updates and deletes ran mixed: four
  KV/document workers, one SQL writer and one SQL reader doing wide
  `ORDER BY`, `GROUP BY`, `JOIN` and `JOIN` with `GROUP BY`.
- Grant-0 reclaim with reads running, idle close and wake, graceful restart,
  and restart after SIGKILL.

## Results

| | first run | recheck |
| --- | --- | --- |
| acknowledged writes | 77,194 | 77,205 |
| refused writes (all `busy` or follow-on) | 274 | 263 |
| unknown write outcomes | 0 | 0 |
| value mismatches | 0 | 0 |
| OOM events | 0 | 0 |
| peak server cgroup memory | 49.98 MiB | 49.96 MiB |
| of which sampled peak anonymous memory | 5.87 MiB | 5.83 MiB |
| reclaim, bytes before → after | 34,125,287 → 9,843,470 | 34,120,397 → 9,835,988 |
| reclaim time | 0.37 s | 0.41 s |

Every acknowledged write and delete was read back after the write phase,
reclaim, idle wake and both restarts: 24,000 KV and document entries and 1,016
SQL rows, plus the entries added after each restart. SQL counts and the four
queries matched the model exactly.

All 20 scoped-access checks behaved as expected, before and after restart.
Table, collection and KV prefix grants did not cross datasets despite the
shared names, and the tenant row filter applied to reads and updates.

Out-of-bound statements were refused with no partial effect: `limit` for more
than 64 result rows, 128 sort rows or groups, 512 visited rows, 32 inserted,
updated or deleted rows, 16 columns, 512 text bytes, a response over one frame,
and reclaim grant 1. `CREATE INDEX`, `DROP TABLE`, a duplicate primary key and
DML through `sql_read` returned `invalid_operation`.

## `busy` is frequent with SQL on

Nothing was retried. With `economy_sql` the server allows four active
transactions per project (documented in `deploy/harbor/README.md`), shared by
document and SQL calls, reads included. It also runs one SQL statement at a
time.

| first run, mixed phases | refused `busy` | succeeded |
| --- | --- | --- |
| document writes | 219 | about 26,700 |
| SQL writes | 53 | 784 |
| SQL reads | 185 | 1,023 |
| KV puts | 0 | 24,000 |

A documents-only control with the existing
`economy_documents_acceptance.py` (2,000 records, commit `2212e246`) recorded no
refusals. Its report is not kept here. An application that enables SQL has to
handle `busy` on document calls too.

Two inserts in the first run and one in the recheck returned
`invalid_operation` because the preceding delete of that id had been refused.
The harness counts these as follow-ons.

`busy` also dominated contended moments:

- **Wake:** of nine simultaneous reads, one succeeded in each of three bursts.
  No SQL read succeeded in any burst. Later sequential reads all succeeded.
- **Reclaim:** of the reads probed around it, 17 of 26 or 27 per dataset were
  `busy`.

## Limitations

- One project, one server and two runs on one host, with the client on the same
  machine.
- The SQL dataset is about 1 MiB. Memory under much larger SQL tables, several
  economy projects or many connections was not measured.
- Peak cgroup memory includes page cache. It is not a bound for other
  workloads.
- The data quota was never filled, so quota refusal was not exercised here.
- Reclaim ran with concurrent reads and no concurrent writes.
- SIGKILL happened between requests. There is no power-loss or in-flight write
  claim.
- A local release build, not a packaged release artifact. No store encryption.
- Latencies in the reports are from a shared host and are not a benchmark.

The harness removed its containers and lab directory after each run. It changed
no host configuration and removed no images.

## Concurrent reclaim and overwrite check

The [maintenance driver](../../../scripts/benchmarks/kv_competitors/maintenance.py)
ran against the release-mode 2db2e558 binary on Atlas. Run it as
`python3 scripts/benchmarks/kv_competitors/maintenance.py target/release/emda-server`
on Linux with Docker and OpenSSL. The server used two CPUs, 64 MiB with no
swap, and a 256 MiB economy project. The client ran separately. Two writers
per model updated disjoint halves of 24 IDs. All three models used the
same IDs. An administrator requested grant-zero reclaim five times at
ten-second intervals while all six writers continued.

[Results](maintenance.json) show 344,906 confirmed updates and 113 busy
responses, with no automatic retries. All 72 final values matched the last
acknowledged revisions. Successful request p99 was 2.27–2.35 ms, with a
9.66 ms maximum. Maintenance took 37–46 ms. Server peak was 8.82 MiB, no
OOM. This exercises repeated overwrites of a tiny live set. No delta fold
was needed and the worker was removed after verification. Larger data and
long-running pressure require separate tests.
