# Can late writers join a Linux V3 commit during data writeback?

Keep the existing commit path. Waiting for data writeback before
updating the witness made a 4,142-byte single append 5.8% slower by
median paired p50, above the 3% screening limit. With a second append
after writeback, every pair took longer than writing both records
together. Queue throughput with actual arrivals remains unmeasured.

The [TLS trace](../2026-12-13-tls-sync/) found about two writes per sync
with four clients. A [timer-based experiment](../2026-12-13-tls-gather/)
had mixed results. This screen instead times the window available if a
leader starts data writeback first and admits another writer immediately
after it completes. The two screening criteria were a median wait of at
least 100 µs and at most 3% added single-append latency at both sizes.

## Linux file model

Atlas x86-64, Linux 6.12.118+deb13-amd64, ext4 on /var/tmp, Python
3.13.5. Each file starts with a 28-byte placeholder and a 36-byte
user.db.commit.v3 xattr. Each iteration appends synthetic bytes, replaces
the xattr with a new boundary, then calls full fsync. The wait uses
sync_file_range on the first append with WAIT_BEFORE, WRITE, WAIT_AFTER.
Times include Python overhead. Each file and final marker were compared
in full after close. There is no database encoding, crash, queue or TLS
in this model.

| Arm | Append pattern | 110 B p50 / p99 µs | 4,142 B p50 / p99 µs |
|---|---|---:|---:|
| A | One | 848 / 1,559 | 898 / 1,777 |
| B | One then wait | 879 / 1,702 | 955 / 2,034 |
| C | Two together | 867 / 1,549 | 968 / 1,786 |
| D | One, wait, append one more | 1,027 / 2,026 | 1,267 / 2,147 |

Eight rotated rounds per size and arm, 32 warmups and 512 timed syncs
per file. The table gives medians of per-file percentiles. Median
within-round p50 changes for B vs A were +2.3% and +5.8%. B's wait
itself took 190 and 228 µs. D vs C added 16.5% and 27.4%. C assumes
both records are ready at the start. D could still save a separate sync
when the second record arrives late. That potential saving depends on
arrival timing, the number of joiners and the cost when nobody joins.

## Replay

From this directory run the following to check the archived series.

```sh
sha256sum -c SHA256SUMS
python3 -B review.py
```

For a new series on Linux x86-64 with writable user xattrs, use a fresh
directory on the filesystem being evaluated. The probe removes only its
temporary files. Keep the new samples separate from the archived series.

```sh
set -eu
work=$(mktemp -d /var/tmp/emda-join.XXXXXXXX)
cp probe.py review.py "$work/"
cd "$work"
python3 -B probe.py >rows.jsonl
gzip -n rows.jsonl
python3 -B review.py
```
