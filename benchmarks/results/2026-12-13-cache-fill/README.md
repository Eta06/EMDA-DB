# Fill verified blocks directly in cache storage

Mac arm64, Rust 1.100.0, default features, one thread issuing sequential
GET requests, no cgroup or artificial memory ceiling. On this workload
median wide throughput increased 1.3%. The hot control and cache-disabled
rates changed by less than 0.2%. The small difference is descriptive.
It does not establish a benefit under Linux memory pressure.

| Cache | Phase | Build | GET/s | p50 µs | p99 µs | Hits | Misses |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| 8 MiB | wide | base | 161358 | 10.875 | 13.063 | 9914 | 10086 |
| 8 MiB | wide | new | 163445 | 10.833 | 12.876 | 9914 | 10086 |
| 8 MiB | hot | base | 1931543 | 0.458 | 0.584 | 19963 | 37 |
| 8 MiB | hot | new | 1932441 | 0.458 | 0.584 | 19963 | 37 |
| off | wide | base | 91606 | 10.750 | 15.334 | — | — |
| off | wide | new | 91483 | 10.730 | 14.958 | — | — |
| off | hot | base | 95672 | 10.291 | 13.313 | — | — |
| off | hot | new | 95679 | 10.291 | 13.167 | — | — |

[Default](default.jsonl) and [disabled](disabled.jsonl) report 16 processes
each. Compare 141c34a0 with 99605742. The measured builds preceded a CLI
usage string correction and the test-only log corruption check. Each arm
used the same benchmark code. Build each with
`cargo build --locked --release --example economy_index_bench` and copy
the executable to a separate path as `base` or `new`. From a fresh directory
containing those binaries run

```bash
mkdir fixture
./base economy fixture 500000 prepare
for capacity in 8388608 0; do
  for cycle in 1 2 3 4; do
    for build in base new new base; do
      EMDA_BENCH_BLOCK_CACHE_BYTES="$capacity" "./$build" economy fixture 500000 cache-read
    done
  done
done
```

Each process checks 20,000 values per phase using the same seed. Warmup
and wide use 500,000 possible keys. Hot uses the first 64. All 1,920,000
values matched. Each table cell summarizes eight trials by median.
Per-phase cache counters and payload bytes matched exactly in both arms.
The engine bypasses counters with caching disabled. Each process CPU
sample in the JSON lines includes opening and all three phases, measured
once with Python getrusage(RUSAGE_CHILDREN) and repeated on the rows for
that process. The default median fell from 0.2980 s to 0.2945 s. With
caching disabled it rose from 0.6827 s to 0.6885 s. No allocation counter,
peak RSS or physical I/O measurements were taken.
