# Opt-in NOREUSE open verification (b524e757) — Atlas, 64 MiB cgroup

Linux 6.12, one fixture: prepare without a limit, then 100k distinct writes
inside 64 MiB. Each arm is a warming read pass (flag off), then a reopen
plus the same keys with `EMDA_PROBE_VERIFY_NOREUSE` off or on, in the order
0 1 1 0 0 1 1 0. Raw output: `noreuse-ab.log`.

| arm | reopen | open read | post-open read p50 / p99 |
|---|---|---|---|
| off (4 runs) | 0.84–0.90 s | 101.6–103.7 MiB | 320–439 µs / 933–1,623 µs |
| on (4 runs) | 0.83–0.98 s | 103.7–103.8 MiB | 325–454 µs / 1,086–1,747 µs |

After every measured pass the cgroup shows the same split: 20 MiB inactive
file, 32 MiB active file and 0 MiB anon.

Verdict: no measurable effect. On this kernel the advice does not keep the
verification scan from turning over the cgroup's page cache. The probe stays
opt-in and off. The next candidate is O_DIRECT for the fixed-prefix scan,
as agreed with Sol: same inode, statx alignment and a buffered unaligned
tail.
