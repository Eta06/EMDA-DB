# Queue-policy screening for durable KV on Pi 5

The fixture used one embedded preallocated binary on CPUs 0–1
with ext4 on NVMe. All variants waited for the log and independent
boundary before index publication and acknowledgement. The mixed
fixture wrote and immediately read 1,000 distinct keys per client.
The batch fixtures used atomic groups of 1,000 keys. The large
batch fixture reached 1,024,000 keys per case. This screen recorded
366 cases and verified 15,829,000 exact pairs after reopening.

The current mode uses the prototype's default behavior. Gather
copies small writes into one contiguous buffer. Clear releases the
finished pending-key map in bulk when the queue is empty.
Deferred sends completed wakes after the coordinator unlock.
Shared uses the shared waiter path. Threshold12 raises the private
wait threshold. The remaining labels combine these options.

The dedicated confirmation uses the same screened binary after
selecting a policy. The selector ranks candidates with measured
three- and sixteen-client cases by their worse ratio to the
respective current latency, then by the product of both ratios.
The selection table records the exact input hash and executable.
The confirmation runs on a fresh rotation with pinned competitor
versions, separate from these screening rounds.

The selected confirmation mode is **both**.

At sixteen clients in the mixed fixture, the combined mode lowered
write p99 from 3.158 to 1.378 ms and the completion window from
622 to 568 ms. At three clients its write median fell from 0.491
to 0.487 ms and p99 rose from 1.895 to 1.983 ms. The large-batch
window fell from 1.599 to 1.520 s. The fresh confirmation measures
the candidate against all three competitors.

| Mode | 3-client p50 ratio | 16-client p50 ratio | Worse ratio |
| --- | ---: | ---: | ---: |
| current | 1.0000 | 1.0000 | 1.0000 |
| gather | 1.0007 | 0.9880 | 1.0007 |
| clear | 0.9950 | 0.9656 | 0.9950 |
| both | 0.9924 | 0.9644 | 0.9924 |
| deferred | 1.0010 | 0.9710 | 1.0010 |

| Workload | Clients | Mode | Write p50 / p95 / p99 (ms) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| mixed | 3 | current | 0.491 / 1.731 / 1.895 | 501.44 | 5,983 | 0.067 | 3.88 |
| mixed | 3 | both | 0.487 / 1.784 / 1.983 | 496.23 | 6,046 | 0.066 | 3.94 |
| mixed | 3 | clear | 0.489 / 1.817 / 2.013 | 500.24 | 5,997 | 0.066 | 3.84 |
| mixed | 3 | deferred | 0.492 / 1.753 / 1.984 | 499.73 | 6,003 | 0.068 | 3.88 |
| mixed | 3 | gather | 0.492 / 1.742 / 1.884 | 500.46 | 5,995 | 0.067 | 3.94 |
| mixed | 8 | current | 0.516 / 0.724 / 1.103 | 522.08 | 15,323 | 0.117 | 5.88 |
| mixed | 8 | both | 0.514 / 0.565 / 0.637 | 519.74 | 15,392 | 0.114 | 5.98 |
| mixed | 8 | both-threshold12 | 0.521 / 0.653 / 0.965 | 525.07 | 15,236 | 0.120 | 6.00 |
| mixed | 8 | clear | 0.515 / 0.564 / 0.676 | 522.85 | 15,301 | 0.115 | 5.88 |
| mixed | 8 | clear-threshold12 | 0.523 / 0.682 / 1.071 | 537.35 | 14,888 | 0.126 | 5.88 |
| mixed | 8 | deferred | 0.512 / 0.558 / 0.667 | 520.56 | 15,368 | 0.112 | 5.86 |
| mixed | 8 | gather | 0.513 / 0.554 / 0.693 | 520.69 | 15,364 | 0.116 | 5.98 |
| mixed | 8 | shared | 0.522 / 0.686 / 1.141 | 534.86 | 14,957 | 0.124 | 5.88 |
| mixed | 8 | threshold12 | 0.526 / 0.701 / 1.000 | 544.57 | 14,691 | 0.124 | 5.88 |
| mixed | 16 | current | 0.578 / 1.032 / 3.158 | 622.01 | 25,723 | 0.215 | 9.12 |
| mixed | 16 | both | 0.557 / 0.713 / 1.378 | 568.26 | 28,156 | 0.197 | 9.36 |
| mixed | 16 | both-threshold12 | 0.554 / 0.613 / 0.735 | 567.11 | 28,213 | 0.192 | 9.36 |
| mixed | 16 | clear | 0.558 / 0.749 / 1.478 | 574.13 | 27,868 | 0.197 | 9.11 |
| mixed | 16 | clear-threshold12 | 0.555 / 0.636 / 0.961 | 573.05 | 27,921 | 0.205 | 9.09 |
| mixed | 16 | deferred | 0.561 / 0.813 / 1.602 | 623.73 | 25,652 | 0.197 | 9.11 |
| mixed | 16 | gather | 0.571 / 0.843 / 2.269 | 636.72 | 25,129 | 0.222 | 9.34 |
| mixed | 16 | shared | 0.578 / 0.762 / 1.320 | 584.98 | 27,351 | 0.223 | 9.12 |
| mixed | 16 | threshold12 | 0.561 / 0.732 / 1.362 | 574.81 | 27,835 | 0.202 | 9.12 |
| batch | 3 | current | 3.612 / 7.568 / 9.577 | 4.25 | 706,480 | 0.012 | 4.36 |
| batch | 3 | both | 3.350 / 5.621 / 8.816 | 3.65 | 821,059 | 0.012 | 4.29 |
| batch | 3 | clear | 3.393 / 5.820 / 8.008 | 3.76 | 796,883 | 0.012 | 4.10 |
| batch | 3 | gather | 3.689 / 6.516 / 7.128 | 4.22 | 710,695 | 0.012 | 4.36 |
| batch | 16 | current | 18.247 / 21.160 / 24.465 | 21.21 | 754,322 | 0.042 | 9.12 |
| batch | 16 | both | 16.735 / 19.460 / 21.006 | 19.93 | 802,901 | 0.040 | 9.28 |
| batch | 16 | clear | 15.675 / 19.895 / 21.776 | 17.80 | 898,938 | 0.040 | 9.62 |
| batch | 16 | gather | 17.444 / 21.376 / 21.568 | 20.17 | 793,082 | 0.041 | 9.12 |
| large-batch | 16 | current | 23.949 / 32.479 / 38.237 | 1599.10 | 640,361 | 2.676 | 171.53 |
| large-batch | 16 | both | 23.587 / 27.870 / 34.127 | 1520.28 | 673,559 | 2.657 | 161.98 |
| large-batch | 16 | clear | 23.665 / 31.272 / 36.980 | 1476.73 | 693,424 | 2.689 | 167.69 |
| large-batch | 16 | gather | 23.716 / 27.550 / 29.440 | 1475.65 | 693,934 | 2.636 | 164.83 |

[Summary](summary.json) includes read percentiles and the selection details.
The [raw archive](raw-results.tar.gz) holds all measurements and sources.

The selected mode passed 697 storage and transaction tests on
AydinServer, including 656 library tests, 16 durable-witness tests,
and the atomic-batch, admission-limit, preallocated-log and read-set
suites. The [test log](aydinstorage-tests.log.gz) records the
two source fingerprints, the test counts and the fault cases.
