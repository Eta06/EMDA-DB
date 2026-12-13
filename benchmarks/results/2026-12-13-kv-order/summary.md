| Deployment | Median ops/s | Range | GET p50 µs | Overwrite p50 µs | Overall p99 µs |
|---|---:|---:|---:|---:|---:|
| ordinary | 1,266 | 1,230–1,402 | 149 | 1,074 | 1,726 |
| economy | 1,368 | 1,155–1,452 | 137 | 1,048 | 2,059 |
| redis | 1,380 | 1,164–1,556 | 153 | 1,035 | 1,580 |
| postgres | 2,347 | 1,816–2,516 | 168 | 547 | 960 |
| mongodb | 1,132 | 910–1,252 | 482 | 1,055 | 1,890 |
| sqlite | 2,163 | 1,956–2,355 | 17 | 684 | 1,472 |

| Deployment | CPU s | Read MiB | Written MiB | Peak bounds MiB |
|---|---:|---:|---:|---:|
| ordinary | 0.57 | 0.00 | 3.50 | 19.21–27.01 |
| economy | 0.55 | 0.00 | 3.50 | 19.21–26.85 |
| redis | 0.89 | 0.00 | 3.51 | 28.18–39.95 |
| postgres | 0.99 | 0.00 | 7.57 | 89.75–119.42 |
| mongodb | 1.70 | 0.00 | 3.53 | 142.99–171.84 |
| sqlite | 0.20 | 0.00 | 9.54 | 22.38–22.38 |

Throughput wins within the same block of six launches

- ordinary over economy 2/6
- ordinary over redis 2/6
- ordinary over postgres 0/6
- ordinary over mongodb 6/6
- ordinary over sqlite 0/6
- economy over ordinary 4/6
- economy over redis 4/6
- economy over postgres 0/6
- economy over mongodb 5/6
- economy over sqlite 0/6
