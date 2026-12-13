# Durable KV across six deployments

## 1 client, 64 B per value

[Raw launch schedule](1-64/order.log)

Each launch timed 1,000 requests including 382 reads.

| Deployment | Median ops/s | Range | GET p50 µs | Overwrite p50 µs | Overall p99 µs |
|---|---:|---:|---:|---:|---:|
| ordinary | 1,327 | 842–1,473 | 142 | 1,070 | 2,064 |
| economy | 1,446 | 1,254–1,524 | 136 | 993 | 1,420 |
| redis | 1,351 | 1,201–1,432 | 141 | 1,037 | 1,665 |
| postgres | 2,307 | 1,901–2,493 | 184 | 563 | 869 |
| mongodb | 1,121 | 891–1,269 | 507 | 1,064 | 2,053 |
| sqlite | 2,377 | 2,225–2,791 | 14 | 676 | 1,268 |

| Deployment | CPU s | Read MiB | Written MiB | Peak bounds MiB |
|---|---:|---:|---:|---:|
| ordinary | 0.59 | 0.00 | 3.50 | 19.19–26.79 |
| economy | 0.56 | 0.00 | 3.50 | 19.20–26.80 |
| redis | 0.94 | 0.00 | 3.51 | 28.01–39.70 |
| postgres | 1.07 | 0.00 | 7.57 | 89.73–119.31 |
| mongodb | 1.75 | 0.00 | 3.53 | 143.01–171.75 |
| sqlite | 0.18 | 0.00 | 9.54 | 22.33–22.33 |

| Deployment | Write share of call time | Write mean µs | GET mean µs | Worst call ms |
|---|---:|---:|---:|---:|
| ordinary | 92.0% | 1,131 | 150 | 11.0 |
| economy | 92.2% | 1,023 | 148 | 5.2 |
| redis | 92.3% | 1,102 | 148 | 9.7 |
| postgres | 84.0% | 582 | 189 | 6.6 |
| mongodb | 77.7% | 1,120 | 521 | 3.7 |
| sqlite | 98.6% | 667 | 15 | 12.7 |

| Paired throughput wins | ordinary | economy | redis | postgres | mongodb | sqlite |
|---|---:|---:|---:|---:|---:|---:|
| ordinary | — | 2/6 | 3/6 | 0/6 | 5/6 | 0/6 |
| economy | 4/6 | — | 4/6 | 0/6 | 6/6 | 0/6 |

## 4 clients, 64 B per value

[Raw launch schedule](4-64/order.log)

Each launch timed 4,000 requests including 1,523 reads.

| Deployment | Median ops/s | Range | GET p50 µs | Overwrite p50 µs | Overall p99 µs |
|---|---:|---:|---:|---:|---:|
| ordinary | 2,994 | 2,513–3,138 | 194 | 1,977 | 3,431 |
| economy | 3,081 | 2,908–3,445 | 205 | 1,876 | 3,167 |
| redis | 2,272 | 2,169–2,503 | 1,591 | 1,854 | 3,345 |
| postgres | 5,486 | 5,066–6,023 | 298 | 908 | 1,698 |
| mongodb | 2,677 | 2,334–2,936 | 1,056 | 1,592 | 3,189 |
| sqlite | 3,635 | 3,226–4,095 | 14 | 350 | 718 |

| Deployment | CPU s | Read MiB | Written MiB | Peak bounds MiB |
|---|---:|---:|---:|---:|
| ordinary | 1.96 | 0.00 | 7.25 | 20.83–28.44 |
| economy | 1.94 | 0.00 | 7.28 | 20.82–28.32 |
| redis | 2.10 | 0.00 | 9.03 | 29.94–41.81 |
| postgres | 2.58 | 0.00 | 18.94 | 89.78–121.14 |
| mongodb | 5.40 | 0.00 | 12.32 | 146.94–177.64 |
| sqlite | 0.54 | 0.00 | 39.40 | 23.92–23.92 |

| Deployment | Write share of call time | Write mean µs | GET mean µs | Worst call ms |
|---|---:|---:|---:|---:|
| ordinary | 93.7% | 2,016 | 216 | 8.3 |
| economy | 93.3% | 1,941 | 232 | 17.9 |
| redis | 66.3% | 1,866 | 1,545 | 8.7 |
| postgres | 81.7% | 946 | 349 | 3.8 |
| mongodb | 70.8% | 1,691 | 1,137 | 7.8 |
| sqlite | 99.1% | 1,169 | 15 | 932.5 |

| Paired throughput wins | ordinary | economy | redis | postgres | mongodb | sqlite |
|---|---:|---:|---:|---:|---:|---:|
| ordinary | — | 2/6 | 6/6 | 0/6 | 5/6 | 0/6 |
| economy | 4/6 | — | 6/6 | 0/6 | 6/6 | 1/6 |

## 1 client, 4096 B per value

[Raw launch schedule](1-4096/order.log)

Each launch timed 1,000 requests including 382 reads.

| Deployment | Median ops/s | Range | GET p50 µs | Overwrite p50 µs | Overall p99 µs |
|---|---:|---:|---:|---:|---:|
| ordinary | 1,283 | 897–1,454 | 165 | 1,115 | 1,923 |
| economy | 1,159 | 1,065–1,327 | 180 | 1,247 | 2,025 |
| redis | 1,363 | 1,195–1,547 | 152 | 1,077 | 1,497 |
| postgres | 2,256 | 1,844–2,674 | 180 | 606 | 840 |
| mongodb | 866 | 664–935 | 477 | 1,613 | 2,837 |
| sqlite | 3,601 | 3,058–4,006 | 20 | 379 | 743 |

| Deployment | CPU s | Read MiB | Written MiB | Peak bounds MiB |
|---|---:|---:|---:|---:|
| ordinary | 0.87 | 0.00 | 6.22 | 21.10–28.67 |
| economy | 0.92 | 0.00 | 6.22 | 21.11–28.52 |
| redis | 1.14 | 0.00 | 6.23 | 29.68–44.55 |
| postgres | 1.32 | 0.00 | 14.41 | 89.72–121.23 |
| mongodb | 1.96 | 0.00 | 6.24 | 149.45–179.70 |
| sqlite | 0.48 | 0.00 | 19.57 | 25.42–25.42 |

| Deployment | Write share of call time | Write mean µs | GET mean µs | Worst call ms |
|---|---:|---:|---:|---:|
| ordinary | 91.4% | 1,153 | 173 | 9.9 |
| economy | 91.4% | 1,278 | 187 | 5.0 |
| redis | 92.1% | 1,087 | 155 | 4.2 |
| postgres | 83.6% | 598 | 187 | 5.2 |
| mongodb | 82.8% | 1,547 | 514 | 19.4 |
| sqlite | 97.0% | 431 | 21 | 18.7 |

| Paired throughput wins | ordinary | economy | redis | postgres | mongodb | sqlite |
|---|---:|---:|---:|---:|---:|---:|
| ordinary | — | 5/6 | 2/6 | 0/6 | 6/6 | 0/6 |
| economy | 1/6 | — | 1/6 | 0/6 | 6/6 | 0/6 |

## 4 clients, 4096 B per value

[Raw launch schedule](4-4096/order.log)

Each launch timed 4,000 requests including 1,523 reads.

| Deployment | Median ops/s | Range | GET p50 µs | Overwrite p50 µs | Overall p99 µs |
|---|---:|---:|---:|---:|---:|
| ordinary | 2,898 | 2,563–3,135 | 244 | 2,008 | 3,368 |
| economy | 2,957 | 2,574–3,238 | 246 | 1,991 | 3,123 |
| redis | 2,102 | 1,766–2,253 | 1,719 | 2,011 | 3,909 |
| postgres | 4,858 | 4,256–5,329 | 338 | 1,042 | 1,960 |
| mongodb | 1,999 | 1,863–2,436 | 897 | 2,481 | 4,821 |
| sqlite | 3,293 | 2,732–3,365 | 20 | 380 | 917 |

| Deployment | CPU s | Read MiB | Written MiB | Peak bounds MiB |
|---|---:|---:|---:|---:|
| ordinary | 3.39 | 0.00 | 18.48 | 29.13–43.65 |
| economy | 3.40 | 0.00 | 18.49 | 29.12–43.74 |
| redis | 3.47 | 0.00 | 20.13 | 39.10–68.08 |
| postgres | 4.19 | 0.00 | 65.44 | 131.03–171.48 |
| mongodb | 7.08 | 0.00 | 26.99 | 173.17–212.48 |
| sqlite | 1.83 | 0.00 | 80.25 | 42.01–42.01 |

| Deployment | Write share of call time | Write mean µs | GET mean µs | Worst call ms |
|---|---:|---:|---:|---:|
| ordinary | 92.5% | 2,041 | 274 | 6.1 |
| economy | 92.2% | 2,004 | 273 | 10.5 |
| redis | 66.2% | 2,016 | 1,675 | 8.0 |
| postgres | 81.6% | 1,072 | 393 | 8.9 |
| mongodb | 79.9% | 2,557 | 1,051 | 15.0 |
| sqlite | 98.9% | 1,217 | 22 | 1,131.7 |

| Paired throughput wins | ordinary | economy | redis | postgres | mongodb | sqlite |
|---|---:|---:|---:|---:|---:|---:|
| ordinary | — | 2/6 | 6/6 | 0/6 | 6/6 | 1/6 |
| economy | 4/6 | — | 6/6 | 0/6 | 6/6 | 2/6 |
