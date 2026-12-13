# One key buffer for multi-key TLS reads

The server now packs up to 64 validated, K-prefixed storage keys in one
byte buffer and builds the borrowed slices from their UTF-8 byte lengths.
This replaces one allocation per key and the outer vector of owned keys.
The request strings, reference vector and result values still allocate.
Authorization, admission, maximum reply size and storage operations are
unchanged. The new TLS test covers a full 65,536-byte encoded key page,
including missing keys, NUL and multibyte characters.

## Local results

macOS arm64, rustc 1.100.0, release builds. A is 1da49e07. B changes only
src/bin/emda_server/project.rs in the executable. Both ran with the same
Rust probe over loopback hybrid TLS. Each arm has 48 process samples per
profile. Values below are medians of per-process means and p99s in µs.
A win is a lower process mean in an adjacent A/B or B/A pair.

| Profile | Keys × bytes | Mean A → B | p99 A → B | Wins / 48 |
|---|---:|---:|---:|---:|
| Ordinary | 64 × 64 | 28.219 → 27.518 | 41.854 → 40.209 | 47 |
| Economy | 64 × 64 | 28.072 → 27.217 | 41.000 → 40.271 | 46 |
| Ordinary | 64 × 1984 | 158.340 → 157.339 | 199.021 → 199.229 | 36 |
| Economy | 64 × 1984 | 157.848 → 156.953 | 197.645 → 198.250 | 38 |

All six runs improved the mean for 64 small values on both profiles.
After economy p99 rose 10.5% in run 2, four further runs checked for a
repeat. Economy p99 was variable, including a 6.0% increase in run 5.
The aggregate p99 difference does not guarantee better tails. The
one-key and four-large-value controls had little consistent change.
All 729,600 timed replies and warmups matched the reference. The probe
checks values outside the timed client call. This measures repeated hot
reads in one session, without disk pressure, parallel clients or Harbor.
It gives no measurement of Linux performance, writes or peak RSS.

## Replay

Use the [batch frame instructions](../2026-12-13-batch-frame/#replay)
with 1da49e07 as the baseline and the revision adding this file as B.
Repeat run.py six times to produce 1.txt through 6.txt in a fresh results
directory. Each line records trial, profile, arm, bytes per value, key
count, calls, mean, p50 and p99 in ns. Run `python3.15 summarize.py` here
to check the archived files and show all shapes, or run the original
analyze.py on each file separately.

Recorded SHA-256 digests

    febe8ae9ddcffc9d872a8fe5b6391680debf4b8d0479b1c2f20b3a11726ff58f  a
    306edab7252550468012fb364d2d9ade9e9382ac2ea3760614d679a822ff9d65  b
    1e9c45680f129f360475293ff1b3db6807569587cc2ab8b309f1448c05ac2693  client

## Linux x86-64 replication

Atlas ran two [Linux series](linux/README.md) using the same binaries.
Ordinary improved on 64 small values in both series. Economy was flat
with default scheduling and improved when the two processes were pinned.
The effect size on this shared VM varies with scheduling. Do not apply
the Mac numbers to a Linux deployment.
