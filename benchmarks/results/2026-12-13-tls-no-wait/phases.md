## 110 bytes per append

| Phase (µs) | Default p50 | Range wait p50 | Default p99 | Range wait p99 |
|---|---:|---:|---:|---:|
| append | 9.92 | 10.42 | 28.03 | 32.00 |
| range | 0.14 | 160.01 | 0.28 | 317.41 |
| xattr | 6.61 | 9.34 | 14.04 | 23.03 |
| fsync | 709.83 | 587.60 | 1294.40 | 899.10 |
| total | 725.82 | 768.20 | 1326.56 | 1194.71 |

## 220 bytes per append

| Phase (µs) | Default p50 | Range wait p50 | Default p99 | Range wait p99 |
|---|---:|---:|---:|---:|
| append | 9.69 | 9.13 | 30.89 | 27.26 |
| range | 0.13 | 163.65 | 0.32 | 280.65 |
| xattr | 6.30 | 8.27 | 18.56 | 17.38 |
| fsync | 703.61 | 532.34 | 1127.07 | 762.09 |
| total | 719.82 | 717.15 | 1156.12 | 1062.95 |
