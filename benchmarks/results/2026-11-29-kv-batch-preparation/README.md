# KV completion scheduling and batch preparation

The mixed cases compare selective completion signaling with the
shared queue wait, with both parallel barriers and the log-first
order. The batch cases use ordered barriers throughout. They compare
preparing child index updates on the commit leader, decoding the
encoded batch before entering the queue, and deriving the same child
locations during encoding. Relative locations are checked and rebased
by the leader. The persistent decoder and index publication rules are
the same in all modes.

All 150 cases ran on Pi 5 NVMe ext4 with CPUs 0–1. They verified
7,512,000 exact pairs after reopening. The large-batch pilot has
1,024,000 keys per case and includes log growth beyond the 2 MiB
initialized reserve. It compares EMDA modes only.

| Workload | Clients | Mode | p50 / p95 / p99 (ms) | Window (ms) | Keys/s | CPU (ms) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| mixed | 3 | parallel-shared | 0.493 / 0.637 / 0.738 | 506.409 | 5,924 | 67.8 | 3.84 |
| mixed | 3 | parallel-selective | 0.488 / 0.520 / 0.550 | 497.225 | 6,033 | 66.5 | 3.84 |
| mixed | 3 | ordered-shared | 0.888 / 0.974 / 1.404 | 911.999 | 3,289 | 70.7 | 3.89 |
| mixed | 3 | ordered-selective | 0.890 / 1.138 / 1.785 | 956.554 | 3,136 | 115.0 | 3.88 |
| mixed | 16 | parallel-shared | 0.573 / 0.747 / 1.310 | 589.096 | 27,160 | 207.4 | 9.05 |
| mixed | 16 | parallel-selective | 0.564 / 0.675 / 1.222 | 576.096 | 27,773 | 200.4 | 9.08 |
| mixed | 16 | ordered-shared | 0.978 / 1.265 / 2.454 | 1003.147 | 15,950 | 212.0 | 9.09 |
| mixed | 16 | ordered-selective | 0.957 / 1.245 / 2.422 | 973.718 | 16,432 | 205.7 | 9.06 |
| batch | 3 | leader | 4.639 / 7.572 / 8.071 | 4.820 | 622,342 | 12.0 | 4.50 |
| batch | 3 | before | 4.195 / 5.134 / 5.261 | 4.812 | 623,414 | 11.9 | 4.45 |
| batch | 3 | encoder | 4.172 / 5.089 / 5.227 | 4.630 | 647,915 | 11.8 | 4.36 |
| batch | 16 | leader | 18.355 / 26.837 / 27.239 | 20.304 | 788,023 | 42.8 | 9.69 |
| batch | 16 | before | 19.000 / 23.177 / 25.182 | 22.074 | 724,849 | 44.7 | 11.34 |
| batch | 16 | encoder | 18.108 / 33.486 / 36.715 | 21.789 | 734,329 | 42.0 | 10.99 |
| large-batch | 16 | leader | 22.621 / 25.609 / 26.673 | 1413.641 | 724,370 | 2653.7 | 155.55 |
| large-batch | 16 | before | 22.427 / 29.811 / 35.650 | 1450.495 | 705,966 | 2666.7 | 149.34 |
| large-batch | 16 | encoder | 24.118 / 33.142 / 36.985 | 1577.368 | 649,182 | 2680.9 | 152.28 |

With 16 mixed clients, selective waits led the write median in
seven of nine paired rounds under each durability order. Paired
medians improved by 6.6 µs with parallel barriers and 32.1 µs
with ordered barriers. The ordered median was still about 398 µs
higher than parallel in the selective comparison.

Before-queue preparation and encoder preparation both increased
the median 16-client batch window. At 1,024,000 keys they raised
the window by 2.6% and 11.6%, respectively. Peak process memory
fell in that large fixture and p99 increased. Encoder preparation
reduced the pooled three-client batch median by about 10%. Both
preparation changes stay experimental due to the high-concurrency
and large-fixture results.

All three preparation modes passed eight atomic-batch and four
preallocated-log tests each in a separate Linux guest. These cover
reopen, a pending complete batch, rejection of a damaged pending
batch, capacity and maintenance. The first timing launch failed on
argument order before taking a sample. The corrected runner reused
the identical binary.

The [summary](summary.json) contains paired results and read
percentiles. The [raw archive](raw-results.tar.gz) includes the
source overlays, runners, fingerprints, logs and individual cases.
Build the release example against the archived base `9e9ee0c5`
and source overlays to reproduce the timed runs.
