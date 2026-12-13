# Bounded grouped reads during economy reclaim

Only the offline economy reclaim copy enables this path. Keys that fit
inline in LiveKey (up to 22 bytes) with 1–512 byte values can share one
read when successive locations move forward with gaps of at most 128 bytes.
At most 64 admitted entries are queued, so the data span is at most
40,832 bytes. The 40 KiB read buffer and up to 64 key/location pairs
(2,560 bytes on 64-bit hosts) are additional temporary storage. This
excludes allocator overhead and the existing Linux hint queue.

Each value still passes its own log CRC before it is emitted. This also
applies to values held inline in the checkpoint. Source and target budgets
are charged before enqueueing. The candidate verification, key order,
witness and exchange protocol are unchanged. After 16 consecutive singleton
groups the rest of that copy reads directly, so a scattered prefix can
prevent gains on a later ordered suffix.

## Whole reclaim time

Median milliseconds across four processes per arm. A is 67d0a12b and B
adds this change. Each trial processes 250,000 16-byte keys with 64-byte
values. The measured interval is the example's reclaim call, excluding open
and the separate full scan. It includes staging, verification, synchronization
and exchange. Negative changes indicate less elapsed time.

| Host | Input | A | B | Change | Faster B pairs |
|---|---|---:|---:|---:|---:|
| macOS arm64 | Ordered | 334.15 | 270.93 | −18.92% | 4/4 |
| macOS arm64 | Scattered | 345.40 | 341.82 | −1.04% | 1/4 |
| macOS arm64 | Ordered, inline | 508.59 | 445.65 | −12.38% | 4/4 |
| macOS repeat | Ordered | 334.88 | 279.37 | −16.58% | 4/4 |
| macOS repeat | Scattered | 334.42 | 334.31 | −0.03% | 3/4 |
| macOS repeat | Ordered, inline | 513.57 | 441.87 | −13.96% | 4/4 |
| Linux x86-64 | Ordered | 843.33 | 757.83 | −10.14% | 3/4 |
| Linux x86-64 | Scattered | 1166.15 | 2000.49 | +71.55% | 2/4 |
| Linux x86-64 | Ordered, inline | 1459.51 | 1351.75 | −7.38% | 3/4 |
| Linux repeat | Ordered | 800.44 | 706.84 | −11.69% | 4/4 |
| Linux repeat | Scattered | 1897.13 | 973.45 | −48.69% | 2/4 |
| Linux repeat | Ordered, inline | 1391.76 | 1370.01 | −1.56% | 1/4 |

Ordered log-backed input showed the clearest benefit across hosts.
Linux scattered results swung in opposite directions with several
2.8–3.2 second samples on both arms. Each arm won four of eight pairs.
The Linux inline result also lacks a consistent paired advantage.
Keep both series, including the slower samples. These small embedded
trials cannot predict TLS request latency or busy replies during maintenance.

Atlas used two CPUs and a 64 MiB Linux container without swap per series.
Both reached 67,108,864 bytes including setup and file cache, with 16,673
and 11,000 memory.max events and no OOM events. The control files include
binary hashes, preparation, input scans, memory limit, peak and events.
All 96 post-reclaim scans matched, covering 24 million row visits across
the same 250,000 keys.

Each layout ran ABBABAAB. The key generator already permutes the upper
eight key bytes. An earlier pilot using only different insertion strides
therefore compared two scattered logs. Here the ordered cases use a
preliminary reclaim to write the log in key order. The scattered case
uses stride 7,919 without that reclaim. Keys and values are identical in
all layouts. The first transition to a compacted log also changes its file
set, so compare A and B within each layout only. Each measured run starts
from a fresh copy of the saved input at its original path. These copies can
warm file pages. There was no global cache eviction.

The first Linux setup used cp -R, which lost the V3 log's user.db.commit.v3
extended attribute. The baseline refused the copy before any timed sample.
The successful Linux run used cp -a to preserve attributes, with the same
binaries in a new container. Both Mac runs used cp -R. These are offline,
disposable benchmark inputs.

The initial macOS pilot grouped scattered keys without disabling the
queue and lost all four scattered pairs. The current results include the
singleton cutoff. The small median change and overlapping ranges on that
layout do not establish a speedup. The two macOS executables had SHA-256
digests in A, B order as follows.

```
567de8368b1dbc231484835865ab8611c4b929d61149cbeed09b313c9a787f5f
5e45fc61b992dcbcd5bc293006db7df75819e6b718d660aef0a24953dcd71378
```

## Repeat

In a fresh directory export Cargo.toml, Cargo.lock, examples, tests/fixtures
and src from 67d0a12b. Apply fixture.patch using git apply. This changes
insertion stride and timer precision only. Copy src/log/live_key.rs and
src/store/{compact,compact_stream}.rs from that baseline to A/ and the
corresponding candidate files to B/. Create an empty trial/ and put run.sh
inside it. On Linux run `sh linux.sh > linux.txt 2> build-and-memory.log`
from the export root with Docker, cgroup v2 and the pinned image cached.

On macOS build the patched example in each source tree with
`CARGO_INCREMENTAL=0 cargo build --offline --locked --release --example economy_index_bench`.
Place the executables in trial/ as A and B. Run `sh run.sh > results.txt`
inside trial/. The archive used the same preparation and timing phases
on macOS with the initial preparation performed separately. The repeat
used run.sh in a new directory with the same binaries. The Mac had
no container limit and its zero memory and I/O counters are unavailable.

Run `python3 -B check.py` beside the archived reports to check the sequence,
store sizes, row counts and full scan SHA-256, then recompute the table.
