# Ordinary TLS writes without the Linux collection sleep

**Keep the default.** [Mixed results](trials.md) cover 24 trials,
33,600 verified reads and 50,400 acknowledged writes. The restart
checks matched 38,976 key states. No OOM kills were recorded.

- With four steady clients the median rate rose 4.2%, winning four of
  six adjacent pairs. Write p99 fell 0.7% and sync count rose 0.7%.
  Both arms still averaged about two writes per sync.
- In bursts the median active rate rose 22.3% and wall rate rose 12.7%.
  With departing clients the median rate fell 8.4% and GET p99 rose
  13.3%. Each case has only two adjacent pairs.
- The one-client control, ineligible for the sleep in either arm,
  varied by 12.6% on throughput with one win per arm. This limits
  confidence in the small steady improvement. No default changed.

## Can the data write overlap arriving clients?

[Separate file probe](phases.md) on Atlas ext4, three ABBA cycles
per size. Per fresh file, 32 warmups followed by 512 measured appends.
Both arms write a 36-byte user xattr and finish each append with full
fsync. The second arm first waits for data writeback of the appended
range with sync_file_range. The default range column measures timer
overhead. Rows show medians of trial quantiles. Individual phase
quantiles do not sum to a total quantile.

At 110 bytes, writeback took 160 µs and total p50 increased from 726
to 768 µs (+5.8%). At 220 bytes it took 164 µs and total p50 was
nearly unchanged. The proposed screen required at least 100 µs for
other writers to arrive and at most 3% extra total p50. The smaller
append exceeded that cost ceiling. No engine change follows from this
probe. It used synthetic bytes with matching header and xattr lengths,
verified the file and final marker on reopen, and never appended late
arrivals. It cannot establish database throughput or crash safety.

## Method

A disposable Atlas x86-64 Linux export of `92041227` used the
[earlier counter patch](../2026-12-13-tls-gather/gather.patch.gz).
[build.sh](build.sh) removes the adaptive wait call from the ordinary
coordinator. The same experimental executable runs both arms. Arm 0
retains the small-group sleep requested for 5 µs after multi-record
groups. Arm 1 bypasses it. In this build the field called `enabled`
identifies the no-wait arm. Neither arm uses adaptive waiting. Zero
`waits` counts only adaptive waits. The no-wait arm still computes
the adaptive target after sync, so the counter costs are asymmetric.
The timer's actual sleep duration was not measured.

The [mixed driver](../2026-12-13-tls-gather/mixed/gather_mixed.py)
uses a separate process for each TLS client. Work consists of 40% GETs
and 20% each inserts, overwrites and deletes, with 64-byte values.
The server has two CPUs of quota and 512 MiB with swap disabled.
Each trial seeds data, verifies reads under load, restarts and checks
every live and absent key. The server closes idle storage between
stages. This tests clean restart. No power loss or error injection here.

Each ABBA cycle pairs adjacent trials. Values are per-arm medians of
trial statistics. Lower counts in the paired column favor the no-wait
arm for latency and CPU. For throughput a lower value is worse.
Active throughput excludes deliberate pauses. Wall throughput includes
them. The host is shared. Three cycles of continuous load and one per
other cell are a screen with limited tail evidence.

## Reproduction

Export Cargo.toml, Cargo.lock, src, examples, tests/fixtures and
sdk/python from the named revision into a private empty ext4 directory
on Linux x86-64 with the pinned Docker images available. Copy build.sh,
run.sh, gather.patch.gz and gather_mixed.py to that directory. Run
`sh build.sh` and `sh run.sh` there. The experimental compiler warns
about the unused adaptive method. The lab requires cgroup v2 and Docker.
Run `python3 phase.py > phase.jsonl` separately on the same filesystem
with no benchmark running. The probe uses Linux glibc and private files.

From this results directory run `sha256sum -c SHA256SUMS`,
`python3 -B check.py` and `python3 -B summary.py` with Python 3.10+.
For a new run use its binary digest and regenerate the output hashes.
