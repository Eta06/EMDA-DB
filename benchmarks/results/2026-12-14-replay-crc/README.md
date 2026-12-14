# Reuse value CRCs during economy replay

Keep the reduced checksum work for large contiguous children. The
stall remains. Across 24 pairs the median paired replay time fell 6.45%
and the publication request fell 5.68%. All 48 restarts verified 786,432
values in total with no OOM.

| 4 KiB metric | A median | B median | Paired change | B lower |
|---|---:|---:|---:|---:|
| Replay ms | 142.83 | 137.92 | −6.45% | 17/24 |
| Publication ms | 158.93 | 154.17 | −5.68% | 16/24 |
| Publication CPU ms | 147.03 | 139.33 | −5.27% | 16/24 |
| Request p99 ms | 3.36 | 3.58 | +4.66% | 10/24 |
| Keys/s | 7,527 | 7,447 | −2.70% | 14/24 |

No whole-loop gain established. Forward and reverse paired replay changes
were −12.53% and −2.47%. Request p99 shifted −1.80% and +8.48%.
Even before publication p99 shifted −1.64% and +7.97%, respectively.
Repeat with the final binary and controlled host load before making a
service claim.

## Scope and method

Start with 5a8c2dcf and the [replay control](../2026-12-14-replay-control/).
Both paths use the same sorted-slot lookup. A computes the nested CRC
over the complete child and then computes the value CRC again. B combines
the CRC of the header and key with the CRC of the value and keeps that
value CRC. Both check the stored child CRC, the enclosing batch CRC and
the log digest. A child spanning recovery chunks uses the existing streaming
path in both arms. No change to acknowledgement, sync or disk format.

One instrumented Linux x86-64 binary on Atlas, two pinned CPUs and
64 MiB including the Python client. Each trial writes 1,024 groups of 16
ordered new keys over TLS and verifies every value after a clean restart.
The replay timer covers the walk during the first delta publication.
Publication latency includes the entire triggering request (number 1,017).
CPU covers the server process during that request. Every pair has one A
and one B, with the launch order inverted for the second series. Paired
changes use the median of 100 × (B/A − 1), so column medians can differ.
Host load and page reclaim vary. Each loop contains only one publication,
so p99 alone does not capture this stall.

## Reproduce

In a disposable source export of 5a8c2dcf, apply probe.patch.gz with
`gzip -dc /path/to/probe.patch.gz | git apply -`. Copy build.sh from
[delta-publish](../2026-12-14-delta-publish/) and run.sh, driver.sh,
reverse.sh, replay.py and review.py from replay-control into the export
root. Apply harness.patch.gz there in the same way. Use the pinned
containers with cgroup v2, CPUs 2 and 3 and disk-backed scratch.

```sh
sh build.sh
cp replay.py saved-forward-replay.py
bash driver.sh "$PWD"
bash reverse.sh
mkdir reverse
mv SHA256SUMS inputs.sha256 pressure.txt rows.jsonl.gz reverse/
cp saved-forward-replay.py replay.py
python3 -B review.py
```

Save the patched forward replay.py before reverse.sh changes it.
To review archived rows without running the benchmark, copy the two
result directories and the three files run.sh, replay.py and review.py
to an empty directory, apply only harness.patch.gz and run review.py.

## Length sensitivity

Run edge.rs as src/main.rs of a release-mode Rust 2021 binary with
crc32fast 1.5.4 and sha2 0.10.9. Each row is value size, trial, mode and
elapsed microseconds. Modes 0 and 1 compute the two CRCs separately and
by combination. Modes 2 and 3 time SHA-256 and a single CRC. Each
mode repeatedly visits the same buffer with a 26-byte prefix and about
64 MiB of total payload per trial. This isolates hot computation.

At 4,096 bytes the median time fell 43.5% on Linux x86-64 and 45.9%
on macOS arm64. At 5,119 bytes it rose 15.7% on the Mac. Combination
cost depends on the number of set bits in the value length. The probe
combines at 4,096 bytes and above. The integrated policy additionally
keeps the previous path below 16 KiB for lengths with more than two
set bits. This has no effect on the measured 4,096-byte workload.
Only that payload size was compared end to end. The probe's process
switch is absent in the integrated code.
