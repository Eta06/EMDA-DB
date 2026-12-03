# Opt-in O_DIRECT open verification (c85e688d) — Atlas, 64 MiB cgroup

Same protocol as `noreuse-ab.md`, run with `EMDA_PROBE_VERIFY_DIRECT`.
Arms in the order 0 1 1 0 0 1 1 0, plus SQLite through the same flow (100k
distinct writes, warming pass, reopen, same keys). Raw output: `direct-ab.log`.

| | reopen | open read | post-open read p50 / p99 |
|---|---|---|---|
| EMDA, direct off | 0.85–0.99 s | 103.1–103.9 MiB | 307–407 µs / 1,129–1,368 µs |
| EMDA, direct on | 0.68–0.78 s | 104.6–104.8 MiB | 302–362 µs / 1,007–1,808 µs |
| SQLite | 0.001 s | 0 | 19–22 µs / 563–823 µs |

Verdict: direct reads make the reopen about 20% faster and leave point reads
unchanged. Verification scans are not what keeps EMDA's reads slow after a
reopen. The working set does not fit in 64 MiB, because each get touches
two pages (an index block and the value in the log), where SQLite reads one
leaf that holds both. The probe stays opt-in.
