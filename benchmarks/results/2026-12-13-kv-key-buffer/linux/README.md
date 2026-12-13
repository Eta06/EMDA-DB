# Linux replication of packed multi-key reads

The [original comparison](../README.md) used macOS arm64. Here A is
1da49e07 and B is 282eb2ae on the Atlas Linux x86-64 VM. Both use the
same Rust client. The first six runs used default scheduling. After seeing
the variation, we repeated the six runs on the same binaries with the
server on virtual CPU 2 and the timed client on virtual CPU 3. Neither
CPU was reserved on the host. Each container had a quota of two CPUs,
512 MiB including clients, no extra swap and only loopback networking.

64 keys with 64-byte values. Medians across 48 processes per arm in µs.
The change column compares the two medians of process means. The paired
column instead takes the median of relative changes in adjacent A/B pairs.

| Scheduling | Profile | Mean A → B | Change | Paired | B faster | p99 A → B |
|---|---|---:|---:|---:|---:|---:|
| Default | Ordinary | 164.447 → 159.113 | −3.2% | −2.47% | 31/48 | 296.198 → 277.938 |
| Default | Economy | 156.036 → 156.415 | +0.2% | −1.14% | 25/48 | 279.291 → 279.392 |
| Pinned | Ordinary | 162.119 → 147.608 | −9.0% | −9.07% | 34/48 | 282.382 → 257.715 |
| Pinned | Economy | 153.952 → 147.953 | −3.9% | −6.94% | 31/48 | 281.892 → 262.139 |

Across four shapes the client verified all 1,459,200 timed responses and
the separate warmups. The new server also passed all ten TLS batch and
conditional KV tests. Ordinary always ran first in each process. Large
changes also appeared for the four-key ordinary control (roughly 8% lower
mean in both series), where fewer key allocations explain little of total
time. Host scheduling, process order and code layout may contribute.
Economy with four large values was 1.1% slower when pinned, with 23/48
wins. The data support keeping the smaller allocation count, with no
general Linux latency guarantee. No storage-pressure or physical RAM
comparison was attempted here.

## Reproduction

In a fresh private directory extract Cargo.toml, Cargo.lock, src, examples,
scripts/tests/fixtures, sdk/python, tests/fixtures and the following paths
from 282eb2ae. Use the repository-relative paths as written.

- benchmarks/results/2026-12-13-rust-batch-decode/batch_decode.rs
- benchmarks/results/2026-12-13-batch-frame

Save the output of `git show 1da49e07:src/bin/emda_server/project.rs` as
before.rs in the scratch directory. Copy [linux.sh](linux.sh) and
[pinned.sh](pinned.sh) there. With the two pinned Docker images available
and CPUs 2 and 3 allowed, run `sh linux.sh` and then `sh pinned.sh`.
The first script replaces project.rs in that scratch tree while building.
The second reuses the executables and sets affinity before exec, outside
the timed calls. See [default log](linux.log) and [pinned log](pinned.log)
for executable, source-file and output digests.

From this archive directory run the following to check the saved results.
The summary prints all shapes, including the one-key control.

```sh
set -eu
grep '  out/' linux.log | sha256sum -c -
grep '  pinned/' pinned.log | sha256sum -c -
python3.15 ../summarize.py --linux
python3.15 ../summarize.py --pinned
```
