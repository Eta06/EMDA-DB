## Stopped worker

| Profile | Route | Identity | Start | Setup | First GET | Total | Second GET | Worker | Ingress | Listener bytes | Upstream bytes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| ordinary | direct | P-256 | 3.254 | 55.063 | 0.323 | 60.562 | 0.176 | 7.87 | — | 1518 / 2358 | — |
| ordinary | direct | ML-DSA-65 | 4.628 | 58.956 | 0.352 | 65.014 | 0.194 | 7.77 | — | 1518 / 15847 | — |
| ordinary | Harbor | P-256 | 3.053 | 2.918 | 56.815 | 60.016 | 2.106 | 7.87 | 6.54 | 1518 / 2354 | 1700 / 2538 |
| ordinary | Harbor | ML-DSA-65 | 4.413 | 3.698 | 57.539 | 61.646 | 2.378 | 7.77 | 6.54 | 1518 / 15843 | 1700 / 16026 |
| economy | direct | P-256 | 3.409 | 52.345 | 0.318 | 57.251 | 0.148 | 8.66 | — | 1518 / 2358.5 | — |
| economy | direct | ML-DSA-65 | 4.295 | 52.740 | 0.311 | 58.187 | 0.152 | 8.56 | — | 1518 / 15847 | — |
| economy | Harbor | P-256 | 3.249 | 2.758 | 53.969 | 56.653 | 1.867 | 8.73 | 6.58 | 1518 / 2355 | 1700 / 2538 |
| economy | Harbor | ML-DSA-65 | 4.709 | 3.871 | 58.383 | 61.961 | 2.413 | 8.58 | 6.46 | 1518 / 15843 | 1700 / 16026 |

## Closed storage

| Profile | Route | Identity | Start | Setup | First GET | Total | Second GET | Worker | Ingress | Listener bytes | Upstream bytes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| ordinary | direct | P-256 | — | 3.123 | 0.810 | 4.123 | 0.195 | 8.71 | — | 1518 / 2358.5 | — |
| ordinary | direct | ML-DSA-65 | — | 3.901 | 0.891 | 5.402 | 0.204 | 8.69 | — | 1518 / 15847 | — |
| ordinary | Harbor | P-256 | — | 3.030 | 3.313 | 6.534 | 1.971 | 8.84 | 6.90 | 1518 / 2355 | 1700 / 2538 |
| ordinary | Harbor | ML-DSA-65 | — | 4.162 | 3.550 | 7.736 | 2.477 | 8.64 | 6.57 | 1518 / 15843 | 1700 / 16026 |
| economy | direct | P-256 | — | 3.097 | 1.333 | 4.490 | 0.221 | 9.48 | — | 1518 / 2359.5 | — |
| economy | direct | ML-DSA-65 | — | 4.011 | 1.204 | 5.240 | 0.207 | 9.41 | — | 1518 / 15847 | — |
| economy | Harbor | P-256 | — | 3.279 | 3.886 | 7.153 | 2.170 | 9.71 | 6.83 | 1518 / 2354.5 | 1700 / 2538 |
| economy | Harbor | ML-DSA-65 | — | 4.214 | 3.998 | 8.165 | 2.359 | 9.57 | 6.58 | 1518 / 15843 | 1700 / 16026 |

## Management mTLS

| Identity | Handshake | List | Total | Gateway | TLS bytes |
|---|---|---|---|---|---|
| P-256 | 1.819 | 0.579 | 2.467 | 6.82 | 2548 / 2395 |
| ML-DSA-65 | 3.892 | 0.653 | 4.606 | 6.62 | 16035 / 15883 |

## First connection control

| Wait ms | Identity | First | Second | Third | First worker CPU ms range |
|---|---|---|---|---|---|
| 0 | P-256 | 61.574 | 2.814 | 2.576 | 40–60 |
| 0 | ML-DSA-65 | 54.148 | 3.216 | 3.275 | 50–60 |
| 100 | P-256 | 55.226 | 2.848 | 2.718 | 50–50 |
| 100 | ML-DSA-65 | 52.332 | 3.460 | 3.625 | 40–50 |
