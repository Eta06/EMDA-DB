# Scanning a folded inline base on Linux

This isolates one read path. Both builds opened **the same EMDAIDX2
checkpoint** with 800,000 inline values. The change lets ordered scans use
the bytes already verified by the checkpoint cursor. Previously the cursor
discarded them and the scan fetched the same values from a shuffled log.

| Execution order | Open s | Scan s | Keys/s | Scan reads MiB |
|---|---:|---:|---:|---:|
| Before | 0.830 | 18.955 | 42,205 | 1,234.57 |
| After | 0.692 | 0.462 | 1,730,609 | 74.77 |
| After | 0.654 | 0.395 | 2,027,765 | 74.77 |
| Before | 0.716 | 17.166 | 46,605 | 1,187.80 |

The two adjacent pairs improved by 41.0× and 43.5× in the scan phase.
Each scan checked every key and value in order, including the last short
page, and hashed the stream against an independent Python reference.
[Raw results](results.jsonl) include both binary hashes, open and scan
read counters from /proc/self/io and memory events. All four runs reached
the 64 MiB cgroup limit including page cache. None had an OOM event.
The read counts reflect storage traffic charged to the process. Opening
verifies the checkpoint and log prefix and can warm the page cache.

These figures apply to a fully inline base, no runs or overlay, and
1,024 entries per page. They exclude preparation, folding, networking and
client costs. Larger values and newer versions still use the log. Inline
writing remains opt-in because it enlarges checkpoints and can increase
fold cost. Default stores and a reclaimed log already in key order will
not see this speedup. No competing engine was measured in this trial.

## Reproduction

Atlas x86-64 Linux 6.12.118+deb13-amd64, shared host. Use a disposable
directory with basename starting with `emda-inline-` containing empty
`bin` and `data` directories. Export `518d280d` and the revision containing
this report separately. Copy [probe.rs](probe.rs) into each export under
`examples/`. Build each with `cargo build --locked --release --example probe`
in rust:1-bookworm (Rust 1.100.0) and place the resulting binaries in
`bin/before` and `bin/after`. The measured candidate predates doc comments
and the separate server-only change, neither of which changes the scan.
Copy [paired.py](paired.py) to the lab root and run there.

```sh
docker run --rm --network none --cpus=2 -v "$PWD/data:/data" \
  -v "$PWD/bin:/binlab:ro" debian:bookworm-slim \
  /binlab/before prepare /data/fixture 800000
python3 paired.py
```

The uncapped setup inserts a deterministic permutation of 16-byte keys
with 64-byte values, folds once, and audits every inline copy against the
log. There is no reclaim. Each measured process runs in a fresh two-CPU,
64 MiB no-swap container. Before each open the driver syncs and requests
eviction only for the fixture files. The host cache is never flushed.
