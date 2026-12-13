# Bound speculative delta reads during scans

On macOS 27 arm64 (M6, Rust 1.100.0), a scan across long gaps between
live entries spent less time decoding future blocks on throwaway cursors.
The actual merge still visits every required block and checks its integrity.
Only the read-ahead cursor stops at a block boundary or 512 changes,
including tombstones. This can shorten coalesced log reads.

| Live / deleted | Page | Before ms | After ms | Change | Block reads before → after |
|---|---:|---:|---:|---:|---:|
| 192 / 12,000 | 1024 | 1.5485 | 0.95425 | −38.38% | 163 → 86 |
| 192 / 12,000 | 16 | 1.7785 | 1.42275 | −20.00% | 244 → 167 |
| 12,192 / 0 | 1024 | 1.89675 | 1.8285 | −3.60% | 167 → 90 |
| 12,192 / 0 | 16 | 4.7815 | 4.55175 | −4.80% | 926 → 849 |

Each cell reports the median of eight process medians, each from 16
timed full scans after warmup. Each process creates fresh stores, with
an empty base and overlay after reopen and one 321,660-byte run.
The sparse case repeats 16 live keys then 1,000 deletes twelve times.
All 1,024 timed scans checked every returned key and value after timing.
These are small warm workloads. The fully live 1024 case was 12.46%
slower in one of four cycles. Multi-run merges, cold disks and server
latency need separate measurements.

## Reproduce

From separate exports of c391a19f and the same source with the changes
to src/log.rs and src/recovered_view.rs in this commit, copy
delta_scan_probe.rs into examples/ in each export. Build each with
CARGO_INCREMENTAL=0 cargo build --offline --locked --release --example delta_scan_probe.
Copy the executables into one directory as base and new, respectively.

```sh
set -eo pipefail
for cycle in 1 2 3 4; do
  for arm in base new new base; do
    ./"$arm" 16 | sed "s/^/$cycle $arm /"
  done
done | gzip -n > paired.log.gz
```

For the separate logical call counts, add `eprintln!("block {index}");`
at entry to BlockRun::read_block in src/checkpoint_store/delta_blocks.rs,
`eprintln!("start {} {limit}", expected.len());` at entry to full_scan,
and `eprintln!("end");` just before its Ok(Scan) return. Rebuild both,
run with argument 1 and gzip each stderr to base.count.gz and new.count.gz.
The warmup and timed scan counts agree. Setup calls outside the markers
are excluded. These counts include reads served by the OS cache.

Run `python3 analyze.py` in this directory to validate both sets of logs.
