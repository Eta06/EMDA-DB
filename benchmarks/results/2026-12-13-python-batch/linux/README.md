# Linux Python batch timing

Same [driver and timing boundaries](../README.md) as the macOS run.
Atlas x86-64 shared VM, Docker with disabled external networking, 2 CPUs
and 512 MiB shared by SDK and server, no swap. Image
`python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d`
provided Python 3.15.3 and OpenSSL 3.5.10. The [Linux server build](../../2026-12-13-observer-writer/)
was identical for both SDKs. The first line of each file pins the inputs.
The candidate passed 21 tests from test_kv_keys and test_kv_get_many_tls.

## Large responses

Medians of session means and session p99s in microseconds. Each row uses
eight fresh sessions per arm per series, with 300 samples per session.
The [main run](main.jsonl) and [repeat](repeat.jsonl) used the same order.

| Profile | Keys × bytes | Mean A → B | Repeat mean A → B | p99 A → B | Repeat p99 A → B |
|---|---|---:|---:|---:|---:|
| Ordinary | 64 × 1984 | 1642 → 1165 | 1526 → 1099 | 2539 → 1630 | 2383 → 1572 |
| Economy | 64 × 1984 | 1654 → 1240 | 1406 → 1017 | 2606 → 1727 | 1975 → 1450 |
| Ordinary | 4 × 32512 | 1508 → 982 | 1538 → 1093 | 2173 → 1372 | 2311 → 1658 |
| Economy | 4 × 32512 | 1612 → 1090 | 1555 → 980 | 2381 → 1473 | 2427 → 1485 |

## Small control

For 64 × 64 bytes, the new decoder is bypassed. In the two 300-sample
series economy p99 fell 11.5% and 1.6%. In the [long control](small.jsonl)
and [repeat](repeat-small.jsonl) it rose 7.7% and 14.5%. Their economy
means increased 4.0% and 2.4%. Ordinary long-control means moved +1.2%
and −0.6%. Each long control used 2,000 calls per session.

A [baseline against itself](aa.jsonl) moved economy mean +1.7% and
p99 +4.7%, and ordinary mean −4.5% and p99 −8.5%. With [arm assignments
reversed](reverse.jsonl), economy p99 fell 3.2% but mean rose 5.2%.
Ordinary mean and p99 rose 2.8% and 3.7%. The economy mean increase in
all three long A/B controls warrants a repeat on a quieter host. These
results do not establish either a small-batch gain or parity.

To reproduce, place base.py, emda_db.py, test_conditional_kv.py and
run.py side by side in the container with EMDA_SERVER set. Run the
driver without flags then with `--control`, twice in that sequence.
For A/A use a separate directory containing the same files with the
baseline SDK copied under both module names. Finally use the original
SDK pair and replace BAABABBAABBABAAB in the driver with ABBABAABBAABABBA
for the reversed control. All six runs matched the reference values
for 313,600 timed calls and 10,240 warmups. Repeated-key local TLS
timing does not measure a networked application's total read cost.

[Paired sessions on separate vCPUs](pinned/README.md) repeat the small control and measure the subsequent key validation change.
