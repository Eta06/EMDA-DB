# O_DIRECT for the open-time index read — Atlas, 64 MiB cgroup

An uncommitted experiment extended `EMDA_PROBE_VERIFY_DIRECT` to the
open-time read of the whole base index file. Its Linux checks passed: the
new tests, the checkpoint tests, checkpoint_delta, the kill test and stable
clippy. The reopen A/B (protocol in `read-diagnosis.md`, arms 0 1 1 0) is in
`index-direct-ab.log`.

| after reopen | probe off: p25 / p50 / mean | probe on: p25 / p50 / mean |
|---|---|---|
| 32 KiB blocks, 8 MiB block cache | 244–278 / 292–368 / 319–500 µs | 246–258 / 304–317 / 372–402 µs |
| inline values, 4 KiB blocks, 1 MiB block cache | 15–21 / 238–322 / 341–541 µs | 16–17 / 291–298 / 369–444 µs |
| SQLite (same session) | 12 / 24 / 254–289 µs | |

Verdict: no measurable effect, so the change was not committed. Reading the
index at open does not cause the post-reopen misses.

The layout result does hold. Inline values with 4 KiB blocks and a 1 MiB
block cache serve a quarter of gets from cache, at p25 15–21 µs against
SQLite's 12 µs. That brings the mean to 341–541 µs against 254–289 µs. The
median miss is still EMDA's gap.
