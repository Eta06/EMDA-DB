# Pending commit key allocations

The ordinary commit coordinator now references pending keys by byte range in
each request's encoded record. The shared overlap map, multiplicity of repeated
keys, durability barriers and index publication stay the same.

Apple M6, macOS 27.0, APFS. Independent builds compared ordinary storage at
`5e4f60a472c37dc27722144756439c2841932369` and the same source plus the
candidate patch. Disjoint clients used the same prepared SQL statement.
The allocation counter ran only during writes, including the commit. CPU,
RSS and wall results came from separate uninstrumented release binaries.

| Workload | Write-phase allocation requests | Requested bytes | Whole-process peak RSS |
| --- | ---: | ---: | ---: |
| 1 client, 1 row | 65 → 64 | 11,531 → 11,482 | See raw results |
| 1 client, atomic 1,000 rows | 20,717 → 19,717 | 2,221,832 → 2,172,832 | 5,423,104 → 5,357,568 bytes |
| 3 clients, atomic 1,000 rows each | 62,154 → 59,154 | 6,668,358 → 6,521,358 | 7,020,544 → 6,889,472 bytes |

Atomic request wall time was 8.27 → 8.30 ms with one client and
18.04 → 17.97 ms with three. Whole-process CPU was 10.55 → 10.25 ms
and 33.62 → 34.04 ms respectively. The repeats establish an allocation
saving, with mixed latency and CPU. All 168 processes reopened and
verified the assigned rows. The focused suites passed 39 concurrency,
atomic batch and failure-injection tests.

See the [machine-readable summary](summary.json) and the [raw results and
reproduction files](raw-results.tar.gz), including the exact engine patch
and the allocation instrument.
