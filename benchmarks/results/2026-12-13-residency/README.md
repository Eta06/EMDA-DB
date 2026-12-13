# Random reads under a shared file-cache budget

The 32.43 MiB managed index was fully resident after all twelve economy
runs. Raising the cgroup limit by 33 MiB left about 33 MiB more of the
96.35 MiB log resident. Median read operations per GET fell by 24.7%.
The six paired reductions ranged from 24.65% to 25.04%. This fell short
of the 30% threshold we chose for pursuing a proposed 7 MiB in-memory
hint table. An increase in memory tests sensitivity to capacity. It
cannot measure the performance of a different index design.

| Median | Economy 64 MiB | Economy 97 MiB | SQLite 64 MiB |
|---|---:|---:|---:|
| Log or SQLite file resident after exit, MiB | 21.46 | 54.48 | 60.35 |
| Process RSS at end of second pass, MiB | 12.60 | 12.64 | 6.87 |
| Device reads per GET | 0.8022 | 0.6039 | 0.5601 |
| Process read volume, MiB | 214.50 | 201.39 | 186.51 |
| Process CPU seconds | 3.83 | 3.065 | 1.76 |
| GET/s | 2,867 | 4,431 | 5,778 |
| p50 µs | 301 | 59 | 19 |
| p99 µs | 2,266 | 1,362 | 1,009 |
| Open plus both passes, seconds | 43.74 | 27.22 | 23.76 |

Six processes per column, one of each per round in all six permutations.
Except for residency and total time, metrics cover the second 60,000
GETs. The first 60,000 warm the cache, then the same seeded generator
continues sampling with replacement. All 2,160,000 results matched the
expected 64 bytes (the value pattern repeats every 251 keys). No OOM
events occurred. SQLite 3.54.1 used WAL, FULL and a cached statement.
Economy used the default 32 KiB blocks, 8 MiB block cache and log-backed
values. The initial checkpoint is a preparation artifact and stayed cold.

Atlas x86-64 Linux, ext4 on vda4, one million 16-byte keys, embedded
single-client reads. Each run used a fresh cgroup with two CPUs and
no swap. We evicted only fixture files and checked residency of files
over 1 MiB with mincore before launch and immediately after exit.
Snapshots cannot establish continuous residency. The guest cgroup
io.stat rios delta on 254:0 counts requests, which can include read-ahead
or merged I/O. It cannot give the fraction of GETs that blocked. CPU is
user plus system ticks at 100 Hz. The host also ran the two endurance
jobs. Timing includes shared-host variation.

## Reproduction

Use c391a19f with the economy_index_bench.rs example from this change.
Build with CARGO_INCREMENTAL=0 and cargo build --locked --release
--example economy_index_bench in
`rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94`.
Our executable SHA-256 was
`93ebc1f3a5c6178080539911a6b589fba8d7eddf322682aa430a0c8df8ac9637`.

Copy the executable and residency.py to an empty private directory on
ext4 with Docker, cgroup v2 and the pinned Debian image available.
Run as the owner of the container-created files. Adjust the device
identifier in report.py when reproducing on a different disk.

```sh
python3 -I residency.py > stream.jsonl
python3 report.py
```

## Follow-up on kernel read-ahead

In a private Linux build, apply [advice.patch](advice.patch) with
`git apply` at the repository root. Rebuild as above. Replace the
probe executable in the same directory, keeping the prepared data.
The experimental binary SHA-256 was
`fb914431042b76f002fd42d250b8d46461f118bd8a5b7f709a3023e75fb2fe28`.
Use the consolidated driver for both runs. Run report.py after both
JSONL files are present.

```sh
python3 -I residency.py --advice > advice.jsonl
python3 report.py
```

Three N-R-R-N cycles used the same binary and 64 MiB economy fixture.
N keeps standard advice. R requests POSIX_FADV_RANDOM on the shared
V3 log after the final handle is selected. The initial experiment tried
to take the shared handle before it was installed and failed. Those
preliminary samples were discarded. The final run logged six successful
advice calls and verified all 1,440,000 results across the twelve runs.

| Second pass median | N | R |
|---|---:|---:|
| Read volume, MiB | 215.53 | 184.78 |
| Device reads per GET | 0.8023 | 0.7793 |
| GET/s | 3,034 | 3,073 |
| p50 µs | 281 | 283 |
| p99 µs | 2,158 | 1,793 |

Read volume fell 14.3%, while request counts fell only 2.9%. Throughput
rose 1.3% across the medians and declined in two of three cycles.
The concurrent endurance runs ended during this series. The shared
handle also serves sequential work, which this experiment did not
exercise. Keep the existing policy.
