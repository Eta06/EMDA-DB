# Power-cut block replay for the preallocated KV Store

The Linux guest used fresh loop images in a private mount namespace
with ext4 ordered data mode. The kernel's
[dm-log-writes target](https://docs.kernel.org/7.3/admin-guide/device-mapper/log-writes.html)
captures completed writes at device flush boundaries and records
force-unit-access writes on completion. Each replay rebuilt a fresh
image only through a named cut, then mounted ext4 and ran the Store's
exact key/value verifier. The replay controller was built from
[pinned xfstests sources](https://kernel.googlesource.com/pub/scm/linux/kernel/git/djwong/xfstests-dev/+/332dd8902b5a95ba14b740ee8cdf80967646318b/src/log-writes/).
This is VM block replay under the target's flush model. Physical
power-loss qualification of Pi NVMe remains open.

## Acknowledged writes

The controller placed marks immediately after each successful
public Store operation, without inserting an extra sync before a
mark. In each of two dispatch modes, replay through the first
mark reopened with the first 63 records. The second mark included
the single write that grew the reserve from 256 KiB to 512 KiB.
The third included a subsequent 16-key atomic batch. All six
replays verified exact contents and exact counts of 63, 64 and 80.

## Interrupted write after 80 acknowledged records

The interposer blocks one inode's data-sync syscall. The controller
marks the cut, observes the absence of any success response, then
kills only the fixture process. Later unmount writes are outside
the replay. Each run also verified a separate replay at the earlier
acknowledged 80-record cut.

| Barrier order | Stalled sync | Recovered at the interrupted cut | Runs |
| --- | --- | --- | ---: |
| Parallel | Boundary | 81 exact keys, including the complete unacknowledged write | 2 |
| Parallel | Log | Open rejected the invalid record header at the advanced boundary | 2 |
| Log before boundary write | Boundary | 81 exact keys, including the complete unacknowledged write | 2 |
| Log before boundary write | Log | Exactly 80 keys, with the unacknowledged write absent | 2 |

Both schedules for dispatching the log worker, late and early, had
the same result in each row. With parallel barriers and the log
sync stalled, the persisted marker moved from offset 330,054 to
334,179. The next log header was still zero. The first 330,054
bytes had the same SHA-256 as the independently reopened 80-key
image. The Store refused the ahead-of-data boundary. No success
was returned for the 81st write. Thus a loss of unacknowledged
data can also make intact earlier records temporarily unavailable
on the parallel path. Falling back to the older prefix at open
could hide a damaged acknowledged write, so recovery failed closed.

The ordered candidate waits for log sync before even writing the
boundary bytes. With the log sync blocked, the test checked that
the in-process marker was untouched. Replay also found the marker
unchanged and opened successfully. With the marker sync blocked,
the log had already synced and replay could adopt the whole
complete unacknowledged write. The change is experimental and the
block-replay result covers these cuts under this model.

## Reproduction

Use the experimental overlay at `9e9ee0c5` from the
[overlapped log-sync report](../2026-11-29-kv-overlapped-log-sync/README.md)
and its `overlap_recovery` fixture. For the ordered candidate,
apply the archived generator to that preallocated log source,
format it and build the same fixture. Compile the pinned
`replay-log.c` and `log-writes.c` with `_GNU_SOURCE` and
`_FILE_OFFSET_BITS=64`. Compile the interposer as a shared
library. Use the supplied scripts only in a disposable Linux
guest with the kernel module loaded and three available loop
devices. The [raw archive](raw-results.tar.gz) includes the
controllers, code overlay, fingerprints and all replay outcomes.
