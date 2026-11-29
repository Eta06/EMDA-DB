# Authenticated replication fanout on three hosts

AtlasServer ran the leader at `81011ecc`. AydinServer and a Raspberry
Pi 5 ran independent followers. Each participating follower host ran
one worker for the data log and one for the SQL log. Both server
architectures were built in release mode from the same checked source.
Each fresh project started with a KV key, a document collection and
an SQL table.

Each run issued 120 sequences of three separately acknowledged writes
over hybrid TLS. Each sequence added a 16 KiB KV value, one document
and one SQL row. The client was on the same host as the leader. Three
rounds rotated the order of zero, one and two follower hosts. The
one-follower case always used AydinServer.

Followers began from independent authenticated seeds. They polled
the private source socket via SSH with pinned host keys. Reverse
loopback forwards and a controller-side forward relayed the SSH
connections between hosts. The fixture used a 128 KiB export page
cap and a 200 ms follower polling interval.

The source write rate divides acknowledged operations by the sum of
the timed three-write sequences. CPU counts time in the leader
worker over the write window, and peak RSS covers that worker since
launch. SSH and follower processes have separate resource usage.
Catch-up reports when the controller saw the last confirmed cursor
for either store on any follower, relative to when it received the
source workload report. It includes relay and controller observation
latency. It measures asynchronous archive catch-up.

| Follower hosts | Median source writes/s | Write sequence p95 (ms) | Median leader CPU (ms) | Median leader peak RSS (MiB) | Catch-up median / max (ms) | Data / SQL pages per follower |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 21 | 147.63 | 435.4 | 8.96 | — | — |
| 1 | 21 | 148.29 | 526.2 | 9.29 | 392.9 / 688.2 | 28–29 / 27–29 |
| 2 | 21 | 152.03 | 640.7 | 9.03 | 520.6 / 575.6 | 29–30 / 29–31 |

All nine runs completed 3,240 acknowledged writes. Each of the nine
follower project copies reached both authenticated checkpoint offsets,
fetched the checkpoint over the pinned channel, and restored with a
fresh encryption key. Reads over hybrid TLS then matched all 1,080 KV
values, 1,080 documents and 1,080 SQL rows across those copies. The
zero-follower controls checked all 1,080 values on their source workers.
A separate 12-sequence pilot also verified restoration on both follower
hosts.

Leader CPU rose 47% from zero to two follower hosts. The source write
rate stayed near 21 operations/s at the serial request rate of this
fixture. The result covers source overhead and follower catch-up at
that load. Partitioned request throughput and saturated replication
capacity require separate measurements.

The [raw archive](raw-results.tar.gz) includes timing samples, confirmed
cursor values, build hashes, platform details and the exact fixture
drivers. The controller needs Python 3.15 with the hybrid TLS group,
SSH access to the three test hosts, and matching release binaries
for both architectures. The fixture creates separate private project
directories, an isolated localhost SSH listener and temporary
loopback tunnels. The leader rejects general commands from both test
identities. The controllers on Atlas and macOS use the checked Python SDK.

## Faster Python client

The same release workers and fixture repeated all nine cases with
the [Python TCP change](../2026-11-29-python-tcp-nodelay/README.md).
Both the leader driver and the restored-project verification used the
updated client. The 128 KiB page cap, polling interval, fixture values
and relay path were held fixed.

| Follower hosts | Median source writes/s | Write sequence p95 (ms) | Median leader CPU (ms) | Median leader peak RSS (MiB) | Catch-up median / max (ms) | Data / SQL pages per follower |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 336 | 11.23 | 291.6 | 8.87 | — | — |
| 1 | 320 | 11.37 | 305.7 | 8.84 | 9548.5 / 10152.1 | 18–18 / 3–3 |
| 2 | 306 | 13.87 | 317.9 | 8.83 | 9952.3 / 9964.0 | 18–18 / 2–4 |

The burst reached 306 acknowledged writes/s with two follower hosts.
Every follower restored all expected values in the same nine-copy
verification. At this rate the 16 KiB KV items drove a backlog in the
data log. Each data follower applied 18 pages, and the final confirmed
cursor arrived at the controller about ten seconds after the source
workload report. The short SQL stream applied two to four pages per
follower. Leader CPU measures the write window. Catch-up completed
in a separate, later window.

The [follow-up archive](fast-client-results.tar.gz) contains the exact
timings, cursor observations, SDK hash and runner variants. A Mac
disk-full error interrupted the first attempt at the third case.
The controller retained the two verified cases, reclaimed build-cache
space and repeated the interrupted case on fresh fixture directories.

## Pacing and export page capacity

AtlasServer, AydinServer and the Pi repeated the two-follower test
with the faster Python client. The source sent 360 three-write
sequences at 50 ms intervals, about 60 durable operations/s. Each
sequence wrote one 16 KiB KV value, one document and one SQL row.
Both followers began from fresh authenticated seed archives.
Three pairs alternated the 128 KiB and 1 MiB leader export caps.
The follower archive cap, 96 MiB scan limit, 200 ms poll interval,
workload and SSH relay stayed fixed.

The catch-up column shows the median and maximum across three runs.
It measures the interval from the controller's receipt of the source
report to its receipt of the last durable cursor across the four
streams. The data-offset column is the median of the lower of the
two data offsets received by the source report, divided by the final
authenticated data offset. Leader CPU covers the write window. Peak
RSS is the process high-water mark measured at the end of that
window. Both timestamps include their SSH delivery latency.

| Leader page cap (KiB) | Source writes/s | Write sequence p95 (ms) | Leader CPU (ms) | Leader peak RSS (MiB) | Catch-up median / max (s) | Data / SQL pages per follower | Data offset at source report |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 128 | 60.1 | 16.86 | 1351.1 | 9.46 | 16.06 / 16.10 | 52–52 / 30–31 | 54.4% |
| 1,024 | 60.1 | 16.54 | 1588.5 | 9.56 | 0.55 / 0.65 | 28–29 / 30–31 | 97.2% |

At about 60 writes/s, the 1 MiB cap reduced median catch-up from
16.06 s to 0.55 s. Each data follower advanced in 28–29 pages, down
from 52. Leader CPU during the write window increased by 17.6%.
Peak leader RSS increased by 0.10 MiB. The CPU measurement ends
before any remaining backlog drains.

The six runs acknowledged 6,480 writes. All 12 recovered projects
matched their authenticated checkpoint and returned every expected
KV value, document and SQL row, for 12,960 verified values. These
results cover an 18-second stream with one write cadence and one
relay topology.

The [page-cap archive](page-cap-results.tar.gz) includes the exact
workload drivers, settings, source and binary identities, samples,
cursor receipts and the table validator.

## Longer write streams and replica drain

The leader used the 1 MiB export cap from the paced comparison.
The same two follower hosts, archive limits, 200 ms poll interval
and authenticated SSH relay were used. Each run sent 1,200 sequences
of three acknowledged writes. Each sequence put a 16 KiB KV value,
wrote a document and wrote an SQL row. After the first 256 sequences,
writes replaced the existing entries in the same order. This grew
the logs while keeping the live set fixed.

Two pairs reversed run order. The paced driver scheduled one sequence
every 35 ms. The unpaced driver sent each sequence as soon as the
previous sequence finished. All writes were sent from one client on
the leader host over hybrid TLS.

Source throughput is the median achieved rate across each pair.
Write latency reports the pooled p95 of the three-operation sequences.
The offset and catch-up columns use the latest controller-observed
durable cursors across the follower streams. Data delivery estimates
durable log progress from the first observed cursor at or above 25%
of the final data offset to the first at or above 75%. It excludes
the other log and counts logical offset progress. Leader CPU covers
the write window and then the interval through checkpoint capture
and drain. Peak RSS is the leader's process high-water mark at that
second sample.

| Source pacing | Writes/s | Write sequence p95 (ms) | Slower data offset at source report | Catch-up median / max (s) | Data pages per follower | Data delivery (MiB/s) | Leader CPU write / drain (ms) | Peak leader RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 35 ms pace | 85.8 | 16.62 | 98.2% | 0.92 / 1.11 | 56–62 | 0.45 | 6012 / 98 | 9.78 |
| Unpaced | 294.2 | 13.76 | 79.8% | 3.56 / 3.78 | 20–20 | 1.31 | 3832 / 265 | 9.41 |

The unpaced runs finished the writes faster and left more data
for followers to apply after the source report. Both modes delivered
every expected change through the last acknowledged boundary. The
paced stream lasted about 42 seconds. The unpaced stream lasted about
12 seconds. These two loads bound the behavior observed on this
relay. They leave the long-run saturation rate undetermined.

The four runs acknowledged 14,400 writes. All eight restores began
from the signed final checkpoint and verified every expected final
KV value, document and SQL row. Across the restores, 6,144 terminal
values matched. The [capacity archive](capacity-results.tar.gz)
contains all samples, cursor receipts, resource snapshots, fixture
drivers, hashes and the table validator.

## Reusing authenticated SSH connections

The unpaced 1,200-sequence workload ran again on the same leader and
two follower hosts. Both variants used the 1 MiB page cap, 200 ms
poll interval, hybrid TLS source writes and the pinned SSH relay.
Two pairs reversed order. The fresh variant authenticated a new
SSH connection for each fetch. The shared variant started one
explicit OpenSSH master per follower host before the write window.
The data, SQL and signed checkpoint requests then opened channels
on that host's master.

The authentication column counts accepted public keys in the isolated
leader SSH daemon, from source startup through both restore checks.
It includes idle polls while restoring the copies. The shared runs
also checked for both live masters before and after the workload.
SSH master establishment is outside the timed write interval.
Leader CPU spans the write window through the durable drain, and
measures the database process separately from the SSH daemon.

| SSH connections | Source writes/s | Write sequence p95 (ms) | Catch-up median / max (s) | Data pages per follower | SSH authentications per run | Leader CPU through drain (ms) | Peak leader RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| fresh | 296.0 | 13.61 | 2.80 / 2.97 | 20–21 | 214–216 | 4019 | 9.45 |
| shared | 288.9 | 13.88 | 0.46 / 0.47 | 38–52 | 2–2 | 4823 | 9.72 |

Reuse reduced median catch-up from 2.80 s to 0.46 s. Each reused
connection stayed authenticated while the followers issued multiple
channel requests. Both shared runs also checked that a command
outside the replication allowlist was refused over each master.
Leader database CPU through drain rose 20.0%, and peak leader RSS
rose 0.27 MiB. The shared runs applied more, smaller data pages
in this workload. The CPU cost of the SSH processes was outside
the measurement.

All four cases acknowledged 14,400 writes and verified the 6,144
terminal KV values, documents and SQL rows across eight restores.
The [SSH reuse archive](ssh-reuse-results.tar.gz) includes timings,
cursor receipts, connection counts, the exact drivers and the
operator configuration check. The first attempted shared case
passed both restore checks but failed the reuse assertion because
duplicate master flags enabled SSH confirmation mode. The corrected
run kept the first fresh-connection result and repeated the affected
shared case using a fresh fixture.

## Delay after confirming a page

The same two follower hosts repeated the unpaced 1,200-sequence
workload using the shared SSH connections and 1 MiB leader page
cap. Both variants used a 200 ms idle poll interval. Two pairs
reversed the case order. The candidate waited 200 ms after
synchronizing and reporting each durable cursor. The control
requested its next page immediately after progress.

Source throughput is the median achieved rate. Sequence latency
is the pooled p95. The catch-up window ends when the controller
receives the final durable cursor. Leader CPU includes the write
and drain windows up to the final cursor, including the checkpoint
capture. Peak RSS is the leader high-water mark at that sample.
The counts cover data pages per follower.

| Delay after a page (s) | Source writes/s | Write sequence p95 (ms) | Catch-up median / max (s) | Data pages per follower | Leader CPU through drain (ms) | Peak leader RSS (MiB) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0.0 | 276.5 | 14.95 | 0.57 / 0.64 | 38–57 | 5079 | 9.85 |
| 0.2 | 298.6 | 13.45 | 0.77 / 0.87 | 23–27 | 4160 | 9.58 |

The 200 ms delay reduced median leader CPU through drain by 18.1%
and peak RSS by 0.27 MiB in this fixture. Median catch-up rose by
0.20 s. Both settings completed all four transfer streams over
two authenticated SSH connections per run. The workload recorded
14,400 acknowledged writes across the four runs. All eight restores
matched their authenticated checkpoint and verified 6,144 expected
terminal values across the two stores.

The [page delay archive](page-delay-results.tar.gz) contains timing
samples, confirmed cursors, resource snapshots, fixtures, the follower
patch, file hashes and targeted test logs.

## Replication as the data log grows

The same two follower hosts ran with SSH reuse, a 1 MiB leader export
page cap, 200 ms idle polling and a 200 ms delay after each durable page.
Each case wrote 4,800 sequences of three acknowledged operations. The
workload used the same 256 keys, document IDs and SQL row IDs after
initial creation. The 16 KiB KV replacements grew the data log to
about 75 MiB. One run targeted a 25 ms source cadence and one ran
without source pacing.

The follower file and apply scan limits were 128 MiB and 256 MiB,
respectively. The pointed recovery scan limit was 384 MiB per store
to allow verification and encrypted publication at this size. A
first fixture attempt was stopped before producing a result when
the restore budget was found to be too small.

The source recorded its data log offset after each 300 acknowledged
sequences. For the intermediate gap estimates, the controller aligns
those source-relative timestamps with receipt of the final source
report. The two clocks are independent, so the estimate includes SSH
delivery and observation error. Terminal offsets and recovered values
are verified directly through the authenticated checkpoint. Logical
data sealed sums the data archive length published at each confirmed
page on each follower. It measures archive payload processed and
excludes encryption framing and filesystem write amplification.

| Source mode | Write window (s) | Writes/s | Write sequence p95 (ms) | Final data log (MiB) | Slower data offset at source report | Catch-up (s) | Leader CPU write / drain (ms) | Peak RSS after drain (MiB) | Logical data sealed per follower (GiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| paced | 120.0 | 120.0 | 16.71 | 75.65 | 99.1% | 1.41 | 33364 / 347 | 9.61 | 4.37–5.94 |
| unpaced | 58.4 | 246.4 | 16.54 | 75.65 | 81.3% | 20.00 | 23900 / 2651 | 9.62 | 2.99–3.14 |

| Acknowledged sequences | Source data offset (MiB) | Paced gap (MiB) | Unpaced gap (MiB) |
| ---: | ---: | ---: | ---: |
| 1,200 | 18.91 | 0.28 | 1.10 |
| 2,400 | 37.83 | 0.58 | 2.16 |
| 3,600 | 56.74 | 0.57 | 7.17 |
| 4,800 | 75.65 | 0.65 | 14.17 |

The paced run kept the sampled gap below 1 MiB. In the unpaced run,
the gap increased as the log grew and catch-up took 20.00 s.
Each data follower sealed multiple GiB of logical archive payload
to reach a 75.65 MiB terminal log. Applying each page publishes a
new full archive. These observations describe the tested limits,
write mix and relay.

Across both runs, the source acknowledged 28,800 writes. Four
restored projects matched all 3,072 expected final KV values,
documents and SQL rows. A separate attempt to restore the paced
checkpoint with a 256 MiB scan budget was refused before publishing
a destination. The [growing-log archive](growing-log-results.tar.gz)
contains all samples, cursor receipts, raw resource measurements,
the fixture, and the verified budget rejection.

## Authenticate input digests while applying a page

A Raspberry Pi 5 applied an encrypted replication page to the
previous data archive from the 75.65 MiB growing-log trial.
The encrypted inputs held about 75 MiB of base data and a
0.65 MiB suffix. Baseline and candidate used the same Rust compiler,
release settings, ext4 NVMe filesystem and CPU affinity. Six pairs
alternated order. Each apply began with warm input file pages
and a new destination pathname.

The optimized apply checks each input digest as it copies the
authenticated bytes into the staged archive. The stage still
undergoes full log and digest verification before durable
publication. The benchmark uses the existing file and scan
admission limits. An independent verifier checked every
output outside the timed apply.

The medians below cover six apply processes per variant.
CPU is child user and system time. Peak RSS comes from the
Linux child high-water counter. The wall timer includes process
startup and durable publication.

| Apply implementation | Wall time (ms) | Process CPU (ms) | Peak RSS (MiB) |
| --- | ---: | ---: | ---: |
| baseline | 918.82 | 695.52 | 10.28 |
| candidate | 722.84 | 509.09 | 10.28 |

The optimized apply reduced the median wall time by 21.3% and
median CPU by 26.8%. It was faster in all six pairs. Peak RSS
had the same measured median. All 12 outputs verified at the
same logical offset. The final candidate archive restored
against the original signed project checkpoint, with the existing
SQL archive. The restored service returned all 768 expected KV,
document and SQL values.

The [apply archive](page-apply-results.tar.gz) contains the
exact patch, binary and input hashes, counters, fixture drivers,
verification results and test logs. The encrypted archives and
archive key stayed on the test hosts.

## Growing-log replication with the faster archive apply

The same AtlasServer leader and two follower hosts repeated the
unpaced 4,800-sequence workload. Every case wrote the same 75.65 MiB
data log. The 1 MiB page cap, 200 ms follower delay, SSH reuse and
signed checkpoint remained part of the fixture. Two pairs reversed the
case order. In the optimized cases, only the follower command
binary changed. AydinServer ran an x86 release build and Raspberry Pi 5
ran its ARM release build. The leader and restore tool used the
baseline releases in every case to check interoperability.

The table shows medians across two runs per variant, with a pooled
three-write sequence p95. Catch-up measures from the controller's
receipt of the source report to its receipt of the last durable cursor.
Write plus catch-up adds the source-local write duration to that
controller-observed interval. The follower CPU samples include the data
and SQL followers and their reaped child processes through drain.
This includes apply, verification and SSH client work. Logical data
sealed sums the published archive payload lengths for confirmed data
pages. Host-pair columns are AydinServer / Raspberry Pi 5.

| Follower implementation | Source writes/s | Write sequence p95 (ms) | Slower data offset at source report | Catch-up (s) | Write plus catch-up (s) | Follower CPU (s) | Logical data sealed (GiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| baseline | 271.7 | 15.67 | 76.9% | 22.72 | 76.05 | 24.01 / 41.44 | 3.06 / 2.96 |
| optimized | 283.6 | 14.00 | 82.5% | 15.63 | 66.44 | 20.96 / 33.04 | 2.99 / 2.94 |

Median catch-up fell 31.2%, and the write-plus-catch-up estimate
fell 12.6%. Follower CPU fell 12.7% on AydinServer and 20.3%
on the Pi. Each data follower still sealed about 3 GiB of logical
archive data over the full case. The faster copies used the same
authenticated cursor and checkpoint procedure.

The four runs acknowledged 57,600 writes. The baseline restore
tool accepted each final data and SQL archive pair against its
signed checkpoint. All eight restored projects returned all 6,144
expected terminal KV values, documents and SQL rows. The
[pipeline archive](apply-pipeline-results.tar.gz) includes the
four measurements, CPU counter reader, fixture drivers, source
and binary hashes, and table validator.
