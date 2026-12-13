# Separating key ownership from group encoding

**Use only the direct buffer change to bound temporary allocations.**
Each encoded point write saves one temporary allocation and a copy of
the header, key, value and checksum (65,565 bytes for an 8-byte key and
64 KiB value). The request still owns the value while it is queued.
The existing group reservation, record CRC, deadline check, append,
sync and publication order are unchanged. All 835,584 inserts across
both runs matched after clean reopen.

The keys arm alone increased paired p99 by 12.2% for four small disk
writers. In the previous regression case the combined arm's paired p99
rose 7.4% here. The prior 15.9% penalty did not reproduce at the same
size. The isolated changes do not establish a single cause for it.

The buffer arm's paired p99 rose 9.0% for four large disk writers in the
main sweep. The longer confirmation showed a 3.6% increase, with lower
peak process RSS in 10/12 pairs (median paired change −3.3%). For small
values p99 fell 4.4% and peak rose 1.0%. Paired throughput was lower by
3.1% for large values and 2.5% for small ones in the confirmation.
This is a memory tradeoff. The disk results do not support a speed claim.
Repeat against the packaged server under mixed TLS traffic before
attributing any gain to deployed workloads.

The baseline and combined builds have the same SHA-256 digests as the
previous experiment for both payload sizes. The [binary inventory](binaries.sha256)
also identifies the two isolated treatments.

## Design

Use the [previous experiment](../2026-12-13-group-encoding/) as a
two-factor comparison. The same release build settings, transaction
boundaries, deadline checks and synchronization apply to all arms.

- **base** uses bc1f0c13.
- **keys** shares request keys with the overlay, uses the last-write map
  for duplicate detection, counts distinct new slots and skips the last
  map insert. This arm still copies each encoded record.
- **buffer** appends each record directly to the reserved group buffer.
  It keeps the original request key, hash set and last-write map.
- **both** combines the two edits from the archived patch.

The [table](table.md) shows per-arm medians. The changes in percent
are medians of within-round ratios to base, so they can differ from
ratios of the displayed medians. A p99 win means strictly lower p99 in
the same round. The four orders balance slot and immediate predecessor
across every four rounds. Eight rounds cover all workloads. Four further
rounds repeat the previous regression case on disk with four writers
and 64 KiB values. Use both absolute medians and paired comparisons.
Hold any change with a repeatable p99 regression over 10%. A throughput
difference in one short disk cell alone cannot establish a general win.

Small is 64 bytes and large is 65,536 bytes. Each writer streams
disjoint sequential 8-byte keys into the embedded economy point path,
one request per key. Each process inserts 1,024 keys except small tmpfs
runs with 8,192. Wall throughput includes fixture generation. p99 uses
nearest rank across requests. CPU is user plus system time for the
entire process including initialization and verification, divided by
keys. Peak is pre-close process VmHWM. Commits count engine group syncs
plus fallback singles. Every trial requires a clean reopen and full
ordered byte comparison. RAM is tmpfs, disk is ext4 on the same shared
Linux x86-64 host. No TLS, memory cap, physical power cut, sustained
growth, overwrites or deletes in these measurements.

## Longer confirmation

Because the buffer arm approached the p99 limit for large values, the
[confirmation](confirm.md) compares it to base on disk with four writers
in twelve adjacent pairs per size. Each process inserts 2,048 keys.
The first arm alternates, and the first payload size changes every two
pairs. This is a follow-up selected after looking at the main sweep.
The same binaries ran on the same host. Keep these results separate.

## Reproduction

Use a checkout containing bc1f0c13 and this directory, Python 3.13,
Git and Docker with rust:1-bookworm cached. The build used image ID
75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94.
Each arm has its own Cargo target and dependency cache. Run the drivers
on Linux outside Docker with /dev/shm available. Start with a fresh
directory on the disk under test and remove it after saving the reports.

```sh
set -eu
out=benchmarks/results/2026-12-13-group-split
lab=$(mktemp -d /var/tmp/emda-split.XXXXXXXX)
python3 "$out/prepare.py" "$lab"
cp "$out"/build.sh "$out"/run.py "$out"/review.py "$out"/confirm.py "$lab/"
cd "$lab"
sh build.sh
sha256sum -c binaries.sha256
python3 -B run.py > runs.jsonl
gzip -n runs.jsonl
python3 -B review.py
python3 -B confirm.py > confirm.jsonl
gzip -n confirm.jsonl
python3 -B confirm.py --review
```

## Correctness checks

On the buffer arm the following group and fault tests passed on Linux
x86-64 and macOS arm64 (10 each), including byte-for-byte log comparison,
SIGKILL, queue order, quota and witness failure. The macOS server-feature
build passed the same 10 checks. The second command passed 23 tests
on macOS. These are focused tests, not the full RC failure matrix.

```sh
cargo test --locked --lib -- checkpoint_store::commit::group:: checkpoint_store::tests::group_commit_faults
cargo test --locked --lib -- checkpoint_store::delta_quota:: record::
```
