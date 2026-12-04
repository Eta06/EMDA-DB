# Verified-block cache 8 MiB vs 1 MiB on the default layout — Atlas, 64 MiB

Default economy layout (32 KiB blocks, no inline values), rotation 8, 1, 1,
8 MiB. Each run: prepare without a limit, then inside 64 MiB a read, 20k
same-key writes, 100k distinct writes, an ordered scan, full record
verification with random keys, a reopen read and a second scan. Raw output:
`cache-default-1.log`, `cache-default-2.log`.

| | 8 MiB (runs 1, 4) | 1 MiB (runs 2, 3) |
|---|---|---|
| RSS after the reopen read | 13.4 MiB | 6.2–6.3 MiB |
| RSS during scans | 13.1–13.2 MiB | 6.0–6.3 MiB |
| Fresh read p50, evicted | 160–169 µs | 187–200 µs |
| Fresh read p50, warm | 157–167 µs | 172–173 µs |
| Reopen read p50 / p99 after writes | 315–322 / 729–904 µs | 286–300 / 1,966–2,166 µs |
| Same-key writes | 1,092–1,171/s | 1,153–1,244/s |
| Distinct-key writes | 968–1,065/s | 935–1,003/s |
| Ordered scan | 2,775–3,008 keys/s | 2,659–3,098 keys/s |
| Full record verification with random keys | 50.9–53.2 s, exact | 42.0–43.7 s, exact |

Verdict: mixed. A 1 MiB cache halves RSS, but evicted fresh reads got about
15% slower in both repeats and the reopen p99 got worse. The server keeps
the 8 MiB default.
