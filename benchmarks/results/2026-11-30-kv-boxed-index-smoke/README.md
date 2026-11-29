# Boxed immutable KV keys on macOS

This diagnostic builds on the
[compact value location](../2026-11-30-kv-compact-location-smoke/README.md).
The ordinary in-memory live-key index stores immutable keys as
boxed byte slices. An index key keeps its length and pointer,
and no capacity field. Its header is 16 bytes versus 24 bytes
for the compact-location reference. The 16-byte value location,
byte ordering, lookup and persistent encoding are the same.
The public scans still return owned byte vectors.

The compact-location reference wrote a 512,000-key ordinary
Store on macOS. The reference and boxed build opened it twice
each and compared the ordered key/value set. The boxed build
then appended 1,000 keys and the reference opened and verified
all 513,000. In total the test verified 2,561,000 pairs.
The code builds used isolated Cargo targets. The reference is
the fingerprinted compact executable from the earlier report.

| Build | Index key header (bytes) | Peak RSS read 1 (MiB) | Peak RSS read 2 (MiB) |
| --- | ---: | ---: | ---: |
| Compact value location | 24 | 54.17 | 54.27 |
| Compact location and boxed keys | 16 | 43.89 | 43.91 |

The boxed candidate reduced median peak process RSS by
19.0% in this debug diagnostic. The accompanying macOS
all-target Clippy run passed. On macOS, 591 storage tests
and 35 atomic batch, checkpoint view and read-set integration
tests passed. The Linux VM passed 12 focused preallocated-log and
atomic-batch tests. In two 16-writer fixtures, the published baseline
wrote the first 1,024 keys and the boxed candidate appended through
8,192 keys. Both binaries independently reopened each cut in ext4
block replay. The eight reopens verified 36,864 exact pairs, including
after reserve growth. These cuts exercise the software device-flush
model. The physical NVMe cut and Pi release latency and scaling
comparison remain open.

The [summary](summary.json) records the replay cuts and individual
process resources.
The [raw archive](raw-results.tar.gz) carries the overlay and
reproduction scripts. Apply the archived cumulative source
patch at `1ceb991b` for the boxed source.
