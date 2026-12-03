# Single-sync commit fixture (disposable experiment, not a store format)

`examples/single_sync_fixture.rs` asks whether one fdatasync per commit
group can keep independent evidence for recovery. Each commit writes a
salted, chained frame and an alternating trailer slot: two pwrite calls at
fixed, separate offsets, then one fdatasync. Recovery is read-only and
fails closed on any suspicious end. Nothing in EMDA-DB's stores uses it,
and there is no product, format or Harbor integration.

## Recovery cases (selftest; macOS APFS and Pi 5 ext4)

| Case | Result |
|---|---|
| Two acknowledged groups after the start, first flipped / zeroed / replaced by an older frame / replaced by a foreign-salt frame | fails closed (later groups were issued) |
| Last acknowledged frame damaged, trailer intact | unknown, fails closed |
| Trailer only, frame cut at every byte below whole | unknown, fails closed |
| Payload only, cut at every byte | none: previous group; partial: unknown, fails closed; whole: that group |
| Trailer cut at every byte | previous groups kept |
| Recovery of a damaged image | file unchanged |
| **Limit:** an acknowledged last group whose frame and trailer both return to their earlier images | byte-identical to the legitimate earlier image, so it reopens one group short. No reader can tell the two apart. |

A missing trailer is not taken as proof that a group was never
acknowledged. Separate pages share one failure domain. There is no
power-loss claim.

SIGKILL: 40 rounds on macOS (1,142 groups) and 60 rounds on the Pi
(12,940 groups). Every reopen held every acknowledged group and at most the
one group in flight.

## Ceiling (Pi 5 NVMe ext4, one writer, 110-byte records, 3,000 commits)

| | groups/s | records/s | p50 / p99 |
|---|---|---|---|
| fixture, 1 record per group | 2,205–2,236 | 2,205–2,236 | 438–448 / 474–520 µs |
| fixture, 16 records per group | 1,969 | 31,506 | 467 / 921 µs |
| SQLite, one writer (`2026-11-29-preallocated-kv-store`) | | 966 | 1,099 µs p50 |
| EMDA baseline, one writer (same report) | | 916 | 1,083 µs p50 |

On Atlas ext4, the same sync pattern without frames measured 2,417/s,
against 1,054/s for today's economy path (append, xattr, fsync).

These are fixture ceilings, not product results. Before any engine
integration, equivalence with the current durability contract has to be
established.
