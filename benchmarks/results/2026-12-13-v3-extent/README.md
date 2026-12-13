# Reserving space and starting writeback before the V3 witness

**Keep the existing V3 append and fsync path.** Starting writeback
before the xattr increased paired mean latency at 4,142 bytes by 1.6%
in the first series and 5.0% in the repeat. Paired p99 rose 16.6% and
12.8%. At 110 bytes the apparent 24.9% p99 reduction shrank to 0.1%
in the repeat. At 65,582 bytes the p99 change reversed sign. Paired
changes and ratios of independently calculated medians can differ.

Reserving space alone tied on wins at the two smaller sizes. At the
largest size its 6.6% lower paired mean came with 34,844 KiB allocated
up front instead of 4 KiB. There is no evidence here to justify that
cost for sparse, idle projects. Combining both changes provided no
consistent benefit across sizes. All 108,672 appends across 132 files,
including warmups, matched after reopen.

## Method

Atlas Linux 6.12.118 x86-64, ext4 on /dev/vda4, Python 3.13.5.
The [probe](probe.py) approximates the file operations of a single writer.
Every append uses pwrite, updates a 36-byte synthetic user xattr on the
same inode and waits for full fsync. Each trial closes the file, reopens
it and compares the header, every record, EOF and final xattr before
reporting timings. The bytes are deterministic, distinct per record
and generated outside timing.

- Control grows the file without hints.
- Reserve calls fallocate with KEEP_SIZE once for the exact final length,
  verifies unchanged EOF after a setup fsync and then appends as usual.
  Knowing the exact final length favours this arm.
- Hint calls sync_file_range with WRITE only after pwrite and before
  setting the xattr. The [earlier experiment](../2026-12-13-tls-no-wait/)
  also waited for the range to complete.
- Both combines the two changes.

Each size uses eight groups of four trials with balanced order within
each set of four groups. The [table](summary.md) shows medians of trial
statistics. Each trial drops 32 warmups before p50 and nearest-rank p99
over 512 appends. The mean includes the reservation and its extra sync
plus all 544 appends. All arms exclude the common initial header sync.
Changes are medians of ratios to control in the same group. A win is a
lower mean. Initial space is st_blocks times 512 after setup. The fsync
share covers all timed appends, excluding setup.

The [repeat](confirm.py) uses six pairs per size in alternating order,
retaining only control and hint. It uses 1,536 measured appends per
trial after the same 32 warmups. The same analysis applies. Each trial
contains fresh files and runs on the same host.

This is a file-level screen. It omits the server, record parsing,
witness validation, locks and queue effects. A clean reopen does not
test power loss, error handling or a crash between write and sync.

## Replay

Run in a private scratch directory on a disposable disk-backed Linux
filesystem with xattrs. SHA256SUMS covers the original uncompressed
measurements and both scripts run on Atlas.

```sh
python3 probe.py > samples.jsonl
python3 confirm.py > repeat.jsonl
gzip -n samples.jsonl repeat.jsonl
python3 review.py
```
