# Sizing an unchanged economy base before reclaim

The verified checkpoint directory already records exact sizes for the
base. When there are no delta runs or overlay entries (including deletes),
B uses those four totals under the same read lock. Any later version still
requires the merged walk. The live-record copy, verification before exchange,
post-exchange reopen and quota formula are unchanged.

| macOS arm64, warm local files | A | B |
|---|---:|---:|
| Median Folded to MarkerBegun, ms | 27.845 | 15.8645 |
| Median whole reclaim, ms | 531.894 | 518.6775 |

All four adjacent pairs were faster with B, by 2.8–42.2 ms overall.
The whole-run median fell 2.5%. The first interval includes marker and
stage setup as well as sizing. The 250,000 keys and their values produced
the same SHA-256 before the initial reclaim and after every measured run.
Both arms repeatedly reclaimed the same already compacted inline data
without writes. Each request replaced 49,750,311 bytes with the same size.
There were four samples per arm, no cgroup limit and no cold-cache eviction.
No gain is established for active overlays, other devices or a busy server.

A block damaged after open may now first fail during copy, after staging.
The operation can therefore require recovery and the server can report
`outcome_unknown`. A test disables the block cache, damages a key in the
base, checks refusal before exchange and rolls back. The damaged source
remains damaged and fails reopen until repaired. Sizing alone is not an
integrity check. Operators should preserve failed media.

## Repeat

Use the 3ef3e2a2 tree for A and apply this revision's
`src/checkpoint_store/delta_reclaim.rs` for B. Only the library and example
are built. In each private source copy apply events.patch with
`git apply`, then run
`CARGO_INCREMENTAL=0 cargo build --offline --locked --release --example economy_index_bench`.
Copy the two executables as A and B into one new directory alongside run.sh.
From there run the following commands, keeping the directory in place for
the lifetime of the managed checkpoint.

```sh
mkdir data
./A economy-inline data 250000 prepare
./A economy-inline data 250000 scan
./A economy-inline data 250000 reclaim
./A economy-inline data 250000 scan
sh run.sh > paired.txt
```

Use `python3 check.py` beside paired.txt to verify the archive or fresh results.
The zero resource counters on this Mac are unavailable measurements.
The original A and B executables had these SHA-256 digests in order.

```
7ba4ed6ff02e69824650f9033e8d1d2027590a521169537f3e83432e8dd780fd
5a20f5a6d30ebcf3ae619a2eec370986d67f9ea855fdace2f8a6aca4f6704bf7
```
