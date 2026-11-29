# Authenticated on-disk publication after SQL block rollover

This prototype builds on the [bounded projection rollover experiment](../2026-11-29-sql-block-rollover/README.md).
The opt-in SQL handle can attach a single managed projection file.
The caller supplies an independent 32-byte verification key. A
domain-separated HMAC-SHA-256 tag authenticates the complete packed file,
including its source-log boundary and digest. Startup also verifies the
canonical log prefix and the appended records under the normal
transaction rules.

After an overlay rebuild, the cached SQL result must validate before the
new projection is eligible for publication. The derived file and tag
are fully written and synced on a private stage. Publication atomically
replaces the old file and syncs the parent. A competing publisher must
win the per-file lock and match the previous authenticated tag. An
older source boundary cannot replace a later one. A query retains its
valid in-process projection if the optional file publication fails.
The SQL log remains the authority for every query result.

The first version rehashes the canonical prefix during rollover. The
second version carries forward the SHA-256 state calculated during
activation and hashes exactly the newly verified records on each
refresh. This reuses the existing log replay digest path. The source
digest is independently verified again on the next activation. The
second version also avoids waiting for a cooperating process holding
the publication lock.

The test suite exercised abrupt child-process exits immediately before
and immediately after rename, injected staging-space and directory-sync
errors, corrupt tags and wrong keys, a stale publisher, and an
attempted boundary regression. The staging cleanup test preserves the
authenticated live file. An end-to-end test creates the next generation,
reopens the store in another process with the same key, and verifies
the data plus a later write. Lock contention preserves the previous
artifact and still returns the correct SQL result. The nine focused
unit checks and 16 SQL integration tests passed. Library and example
Clippy and the Rust 1.85 library check passed.

This prototype targets witnessed ordinary stores with eligible numeric
tables, a trusted projection directory and an independently provisioned
key. The deployment and key lifecycle, physical power interruption and
broader engine integration remain separate qualification work. It has
not been enabled on the default SQL path.

## Kernel-enforced disk-full fixture

On Raspberry Pi, the projection was placed on a 128 KiB disposable
tmpfs. The canonical SQL store used a separate host-backed directory.
With 114,688 filler bytes written, the next allocation failed with
kernel ENOSPC. The canonical update and the filter that triggered a
rebuild both succeeded. The previous projection file was byte-for-byte
unchanged and the publication failure was observable. After the filler
was released, the next durable update and filter also verified. The
archived `sql_packed_enospc` example implements this check.

## Durable publication and restart timing

Each run starts with 50,000 rows and commits 1,400 distinct updates,
checking a prepared filter after each commit. The benchmark compares a
temporary rollover with managed durable publication. The two modes run
in forward and reverse order on macOS and Pi. The trigger column gives
both observations, each of which includes the full filter and the
rollover work. The steady-state median covers the 375 later paired
writes and filters per run. The reopen timings start after the canonical
store has opened. The temporary control attempts to attach the old
file, then runs the canonical filter. The managed mode attaches the
updated file and asserts that it was reused byte-for-byte across reopen.

| Trial | Mode | Trigger filter (ms) | Later paired p50 (ms) | Attach p50 (ms) | First filter p50 (ms) | Attach + first filter p50 (ms) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| mac-v1 | rebuild | 18.047, 15.244 | 4.978 | 3.717 | 4.289 | 8.005 |
| mac-v1 | managed | 29.281, 31.347 | 4.969 | 5.037 | 0.507 | 5.544 |
| mac-v2 | rebuild | 12.484, 3.404 | 3.928 | 3.591 | 4.187 | 7.778 |
| mac-v2 | managed | 29.327, 27.461 | 4.962 | 4.614 | 0.455 | 5.069 |
| pi | rebuild | 13.116, 13.232 | 2.430 | 5.465 | 9.721 | 15.186 |
| pi | managed | 21.791, 21.851 | 2.465 | 6.307 | 1.446 | 7.754 |
| pi-v2 | rebuild | 13.325, 13.176 | 2.478 | 5.513 | 9.378 | 14.890 |
| pi-v2 | managed | 17.499, 17.266 | 2.471 | 6.463 | 1.414 | 7.877 |

Pi V2 median canonical open was 46.628 ms for the temporary control
and 48.678 ms for managed rollover. Whole-process CPU was 2.507 and
2.545 seconds, with peak RSS of 16.227 and 16.500 MiB. These totals
include seed, file preparation and all 1,400 samples. The managed Pi
trigger was about 17.4 ms with the rolling digest and 21.8 ms with the
original prefix rehash. The absolute difference is based on two
observations per configuration. Publication is synchronous in this
prototype and supplies a visible individual-query latency cost.

## Reproduction

Apply `managed-v2.patch` to `d7ab4484` and build the locked release
`sql_packed_rollover` example. Run the archived `measure.py` from the
source root with `PYTHONPATH=.`, the example binary path, and a fresh
work directory. Apply the additional `reproduce-v1-benchmark.patch`
to repeat the initial benchmark binary. The test logs and the
standalone fault fixture refer to V2. `python3 summarize.py .`
reproduces the table and process metrics from the extracted archive.

[Download the prototype patch and raw evidence](raw-results.tar.gz).
