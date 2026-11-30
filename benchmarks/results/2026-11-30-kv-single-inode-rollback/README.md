# Single-file rollback detection in preallocated KV

This offline file-corruption test compares the two-file and one-inode
preallocated layouts in the same experimental executable. A private
ARM64 VM used a temporary ext4 image with ordered journaling. No
production data was involved. The controller wrote 64 records, saved
the record bytes and boundary, and performed an atomic group of 16
additional records. It observed acknowledgement and verified all 80
pairs before editing the closed fixture.

The controller rewrote bytes in place, synchronized the changed file,
and checked that its inode and link count stayed the same. It then
asked the real Store opener to verify the resulting image. An exact
copy of the latest image restored all 80 pairs after each test, with
1,184 pairs verified across the successful opens.

| Injected rollback | Independent boundary file | Boundary in the record inode |
| --- | --- | --- |
| Earlier records with the latest boundary preserved | Open rejected | Open rejected |
| Entire records inode restored to the acknowledged 64-pair version | Open rejected | Open succeeded with 64 exact pairs |
| Earlier boundary with all 80 records preserved | Adopted the verified tail and reopened all 80 | Adopted the verified tail and reopened all 80 |

The complete-inode rollback rolled back both observations of the
commit in the one-inode layout. The immutable identity anchor still
matched the file, so the opener had no surviving evidence of the
16 acknowledged records it lost. The independent boundary detected
the rollback of the records file alone. These are controlled file
edits after a clean close. They do not characterize the probability
of this failure during power loss.

This rules out the one-inode prototype as a replacement for the
existing independently witnessed preallocated mode. Its benchmark
results remain useful as diagnostic evidence. The comparison here
does not change the separately documented V3 metadata-witness
contract for the ordinary Store.

The production layout now has a regression test for a valid earlier
image with the latest marker left in place. It passed all 21
preallocated and durable-witness cases on Linux on both AydinServer
and Atlas. Atlas also passed warnings-denied Clippy for the test target.

[Summary](summary.json) · [Raw fixture and logs](raw-results.tar.gz) ·
[Earlier modeled cuts](../2026-11-30-kv-one-inode/README.md) ·
[Storage contract](../../../docs/STORAGE_TRANSACTION_CONTRACT.md)
