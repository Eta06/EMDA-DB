# Disk use of durable SQL writes

The [durable SQL workload](../2026-11-29-durable-sql-writes/README.md) ran in
three rotated rounds on each host. The Apple M6 Mac used APFS and ran
EMDA, SQLite 3.49.1, PostgreSQL 19.0 and pgrust 0.4-beta (`20911cc`).
The Raspberry Pi 5 used NVMe and ext4 and ran embedded EMDA and SQLite.
Every run checked all acknowledged rows after reopening the store or
restarting the server. The EMDA engine revision was `358f0cda`.

## Embedded process writes on Raspberry Pi

The figures are median increases in Linux `/proc/self/io` `write_bytes`
between setup and clean close. The clock and I/O counter bracket the
requests separately. This counter charges writeback to the process and
does not measure all filesystem metadata writes or NVMe media writes.
File allocation, logical lengths, reads and cancelled writes are
separate counters in the raw output.

| Clients | Writes per client | EMDA | SQLite |
| ---: | --- | ---: | ---: |
| 1 | 1 one-row commit | 16 KiB | 16 KiB |
| 1 | 1,000 separate commits | 15.72 MiB | 19.61 MiB |
| 1 | 1 atomic 1,000-row batch | 96 KiB | 32 KiB |
| 3 | 1 one-row commit | 32 KiB | 64 KiB |
| 3 | 1,000 separate commits | 31.22 MiB | 60.25 MiB |
| 3 | 1 atomic 1,000-row batch | 272 KiB | 128 KiB |

Separate `strace -f -c` runs count the full process including setup and
reopen. For one client, EMDA called `fsync` 1,018 times across the separate
commits and 19 times in the atomic batch case. SQLite called it 1,013
and 11 times respectively. This supports commit frequency as a major
driver of the write gap. The syscall counts are independent of the
untraced timing samples.

## Embedded file footprint on the Mac

These figures show allocated regular-file blocks at two points.
SQLite held its WAL open at the end of the requests. Clean close
checkpointed and removed the WAL. EMDA retained the append-only log.

| One client, 1,000 rows | EMDA after requests → after close | SQLite after requests → after close |
| --- | ---: | ---: |
| 1,000 separate commits | 112 → 112 KiB | 4,076 → 20 KiB |
| 1 atomic batch | 88 → 88 KiB | 68 → 20 KiB |

EMDA added 108,730 logical log bytes for those separate commits and
82,756 for the batch. In the two server engines, the corresponding WAL
position changes were 170,176 and 130,096 bytes. These are record stream
lengths. They exclude device writeback. Each server also reported
96 KiB of table and index growth for both shapes.

See the [raw file snapshots, counters, timings, and syscall
traces](raw-results.tar.gz). The archive includes driver and executable
hashes. For a rerun, follow the durable SQL workload instructions and
put `TMPDIR` on the intended measurement filesystem for the embedded
driver. The server driver reports relation size and WAL-position
snapshots alongside each case.
