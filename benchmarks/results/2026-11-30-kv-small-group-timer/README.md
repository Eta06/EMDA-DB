# Shorter collection for small durable KV groups

The Linux x86 two-vCPU pilot kept the existing lock, queue and dual
sync acknowledgement. It varied the collection window only when the
coordinator expected at most three requests in a contended batch.
The control used 25 µs and the thread's existing timer slack. The
other modes used 5 µs with unchanged slack, 5 µs with 1 ns slack,
or 25 µs with 1 ns slack. The test changes the caller's timer slack
only for the collection scope and restores it when leaving that
scope. The same executable ran every mode.

Each client wrote and immediately read 1,000 keys through the
embedded preallocated Store on ext4. Four rotated rounds at each
client count verified 304,000 exact reopened pairs across 32 cases.
All eight atomic-batch tests and four preallocated-log tests passed
with the 5 µs tight setting. CPU and RSS cover the whole process.

| Clients | Mode | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | current | 2.336 / 2.826 / 5.338 | 3.080 / 7.080 / 12.511 | 1744.07 | 1,720 | 0.160 | 4.15 |
| 3 | existing-tight | 0.547 / 2.756 / 5.320 | 2.800 / 6.611 / 11.050 | 626.58 | 4,788 | 0.145 | 4.26 |
| 3 | short-default | 0.557 / 2.705 / 8.599 | 2.840 / 6.930 / 15.170 | 769.37 | 3,899 | 0.175 | 4.12 |
| 3 | short-tight | 0.572 / 2.874 / 7.918 | 3.070 / 6.841 / 12.460 | 740.04 | 4,054 | 0.177 | 4.16 |
| 16 | current | 2.669 / 4.809 / 7.558 | 1.730 / 6.260 / 10.590 | 3088.42 | 5,181 | 0.345 | 9.91 |
| 16 | existing-tight | 2.639 / 4.876 / 9.840 | 1.800 / 6.420 / 11.500 | 3131.02 | 5,110 | 0.355 | 9.15 |
| 16 | short-default | 2.743 / 5.126 / 9.219 | 1.750 / 6.420 / 10.750 | 3184.08 | 5,025 | 0.353 | 9.17 |
| 16 | short-tight | 2.637 / 5.231 / 10.573 | 1.810 / 6.720 / 13.271 | 3244.04 | 4,932 | 0.424 | 9.19 |

On the three-client fixture the pooled control median crossed a
much slower part of the VM distribution. Its whole-window times
ranged from roughly 0.6 s to 3 s. The 16-client settings increased
write p99 and the 5 µs tight setting used the most CPU. These
results do not establish a reliable production improvement.

The [raw archive](raw-results.tar.gz) has the source generator,
build commands, variant settings, and complete sample data.
