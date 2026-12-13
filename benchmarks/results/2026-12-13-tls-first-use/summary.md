Standalone library medians (ms)

- first_ns: 46.704
- alloc_ns: 24.031
- read_ns: 22.827
- Median combined fraction: 99.72%

| Identity | Arm | READY ms | First setup ms | First fill ms | Next fill µs | Launch to GET ms | Second setup ms |
|---|---|---:|---:|---:|---:|---:|---:|
| P-256 | package | 4.249 | 51.148 | — | — | 56.389 | 2.484 |
| P-256 | control | 3.610 | 50.848 | — | — | 55.530 | 2.487 |
| P-256 | handler | 3.941 | 52.213 | 49.320 | 1.728 | 57.406 | 2.497 |
| P-256 | ready | 52.376 | 2.835 | 48.090 | 1.839 | 56.494 | 2.509 |
| ML-DSA-65 | package | 5.093 | 52.090 | — | — | 57.851 | 3.533 |
| ML-DSA-65 | control | 4.466 | 51.487 | — | — | 57.941 | 3.583 |
| ML-DSA-65 | handler | 5.298 | 53.053 | 49.074 | 1.703 | 59.652 | 3.574 |
| ML-DSA-65 | ready | 54.652 | 3.714 | 49.585 | 2.134 | 59.312 | 3.250 |
