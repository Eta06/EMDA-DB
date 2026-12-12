# Verified inline point sessions on macOS, 2026-12-12

The test calls `get_admitted_with_peek` in checkpoint snapshot and read-set
transaction sessions. Change `949b9cee` lets these reads return verified inline
base values after admission, avoiding a second read from the log.

## Results

All six paired runs took less time per inline read on the candidate for
both session types. All 12,582,912 timed reads passed the checks.
The non-inline controls varied in both directions, including individual
slowdowns of up to 8.71%. Neither showed a consistent slowdown.

| Storage | Session | A median ns/read | B median ns/read | Median paired change | Paired range |
|---|---|---:|---:|---:|---:|
| Inline | Snapshot | 479.4 | 187.9 | −60.88% | −74.65% to −37.73% |
| Inline | Transaction | 430.5 | 154.4 | −64.53% | −67.78% to −63.38% |
| Log | Snapshot | 445.2 | 415.8 | −3.43% | −12.34% to +8.71% |
| Log | Transaction | 396.4 | 394.9 | −0.32% | −16.29% to +7.88% |

For each pair compute 100 × (B / A − 1) from elapsed times for equal
read counts. The table reports the median of those six percentages
alongside the independent medians for each revision. Lower is faster.
A separate baseline smoke test preceded the paired experiment.

## Method

- Local Apple M6, arm64, macOS 27.0 (26A425), rustc 1.100.0
  (0ef1bc386 2026-11-09). Offline release builds, default features,
  four Cargo jobs, separate target directories, incremental compilation off.
- A is v0.8.0 (`09d5af8ed21d9321fe5eb7a0a1f674ba11cda18b`).
  B is `9905718fead2e1c70c6ba00819c417c216119284`.
  Each archive receives the same test-only Rust function. No changes to
  production code. Run order is AB, BA, AB, BA, AB, BA in fresh processes.
- Each process builds two private fixtures using the existing v2 delta
  fixture with the seed key `base`. Insert 512 keys `inline-00000` through
  `inline-00511` in two 256-key batches, publish each, then fold. Each
  64-byte value repeats the low byte of the key number with its first
  four bytes replaced by the little-endian u32 key number.
- Inline comes first (`EMDAIDX2`, 513 audited inline entries including the
  seed), then the same data with inline disabled (`EMDAIDX1`, zero inline).
  Require zero remaining delta runs. For each fixture run a snapshot
  session then a read-only transaction with read-set tracking.
- Each session warms up for 8,192 reads, then times 262,144 reads with
  `Instant`. The index is `step * 173 % 512`, covering every key each cycle.
  No future keys are offered for read-ahead. Check every returned byte,
  admission length and total admission count. Wall time includes per-read
  checks, allocation and drop, excludes fixture creation, audit, warm-up,
  session setup and transaction completion.

## Reproduce

From this directory with Bash, Git, Python 3 and cached locked dependencies,
supply an absolute path to an existing writable temporary parent directory.

```sh
bash run.sh /absolute/path/to/temp-parent > rerun.csv
python3 summarize.py rerun.csv
python3 summarize.py raw.csv
```

The runner extracts only the manifest, lockfile, sources, fixtures and
examples. It removes its private temporary directory on exit.

## Scope

This measures warm successful base hits in a Rust release test binary.
The inline and non-inline checkpoints have different physical layouts.
Compare revisions within each format. The fixture fits easily in memory,
uses the default block size and offers no lookahead keys, so it cannot
estimate gains when the log read is already covered by prefetch. The
sessions reuse a small working set and the transaction repeats previously
recorded reads. The exercise excludes mixed inline/log lookups, overlays,
cold storage, SQL or document processing, server transport and writes.
The revisions also include other changes. Six pairs on a shared Mac
without CPU isolation provide descriptive evidence only.
