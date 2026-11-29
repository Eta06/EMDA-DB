# Linux x86 durable KV completion pilot

The pilot ran on an x86-64 Linux 6.1.0-56 virtual machine with two
vCPUs and ext4 on virtio block storage. Each client issued 1,000
durable writes of distinct keys and verified an immediate read after
every write. Two files were data-synchronized before acknowledgement.
The process was pinned to the VM's two available CPUs. All modes
used the same executable, based on `297307e6`, and ran in a rotating
order over four rounds per client count. All 56 cases reopened and
verified 532,000 exact key/value pairs. CPU and peak RSS cover the
full process, including setup and reopen.

The control uses the existing queue and wake behavior. The modes test
gathering small writes into one contiguous buffer, clearing finished
pending writes in bulk when the queue is empty, combining those two
changes, deferring completed-writer wakes until after the coordinator
lock is released, using only shared wakes, and enabling private waits
from 12 writers instead of 4.

| Clients | Variant | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Completion (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | current | 534.3 / 1014.0 / 4737.3 | 2.7 / 5.7 / 10.7 | 636.51 | 4,713 | 0.145 | 4.18 |
| 3 | both | 535.1 / 2166.6 / 9714.7 | 2.7 / 5.8 / 11.0 | 624.33 | 4,805 | 0.143 | 4.22 |
| 3 | clear | 528.5 / 714.5 / 1512.1 | 2.7 / 5.4 / 8.9 | 624.49 | 4,804 | 0.143 | 4.17 |
| 3 | deferred | 533.2 / 2051.0 / 9699.7 | 2.8 / 5.8 / 11.6 | 623.37 | 4,813 | 0.147 | 4.13 |
| 3 | gather | 537.8 / 735.5 / 1437.8 | 2.8 / 5.4 / 8.8 | 626.16 | 4,791 | 0.142 | 4.19 |
| 3 | shared | 529.3 / 685.2 / 1214.9 | 2.7 / 5.3 / 8.4 | 620.53 | 4,835 | 0.145 | 4.06 |
| 3 | threshold12 | 536.8 / 734.0 / 1515.4 | 2.8 / 5.6 / 9.1 | 634.98 | 4,725 | 0.149 | 4.11 |
| 16 | current | 2615.4 / 4888.5 / 9532.9 | 1.6 / 5.2 / 10.0 | 3102.32 | 5,157 | 0.339 | 9.20 |
| 16 | both | 2618.9 / 4838.2 / 9867.1 | 1.6 / 5.6 / 10.7 | 3199.55 | 5,001 | 0.356 | 9.09 |
| 16 | clear | 2608.3 / 4455.9 / 7076.9 | 1.6 / 5.0 / 9.2 | 3078.03 | 5,198 | 0.337 | 9.20 |
| 16 | deferred | 2619.7 / 4940.1 / 9323.9 | 1.6 / 5.3 / 10.1 | 3247.05 | 4,928 | 0.330 | 9.16 |
| 16 | gather | 2728.3 / 5492.4 / 11623.0 | 1.8 / 6.8 / 13.0 | 3422.25 | 4,675 | 0.478 | 9.18 |
| 16 | shared | 2579.5 / 4718.0 / 8297.4 | 1.7 / 5.7 / 10.3 | 3185.85 | 5,022 | 0.369 | 9.26 |
| 16 | threshold12 | 2540.9 / 2978.6 / 6822.2 | 1.6 / 4.9 / 9.0 | 2968.42 | 5,390 | 0.338 | 9.19 |

At 16 clients, increasing the private-wait threshold reduced write p99
from 9.533 to 6.822 ms and the completion window from 3.102 to 2.968 s.
Bulk pending cleanup also lowered p99 at both client counts. At 16
clients, gather alone took 10.3% longer to finish and used 41.0% more
process CPU than the control. The combination and deferred wakes
raised the three-client p99. The run was an EMDA-only pilot on a VM.
Paired Pi 5 NVMe results are pending before selecting a production
change.

The [raw archive](raw-results.tar.gz) includes request samples, source
overlays, scripts, binary fingerprint, and the x86 verification log.
The build passed eight atomic-batch and four preallocated-log tests.


## Paired follow-up

Eight rotated rounds per client count repeated the control, bulk pending
cleanup, the higher private-wait threshold, and the combination. All 64
cases verified 608,000 exact pairs after reopening. The executable is
identical to the first pilot.

| Clients | Variant | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Completion (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | current | 2476.6 / 4566.3 / 11089.6 | 3.3 / 8.1 / 15.4 | 2859.09 | 1,049 | 0.174 | 4.16 |
| 3 | clear | 2488.5 / 4679.5 / 8944.5 | 3.2 / 8.6 / 16.4 | 2737.10 | 1,096 | 0.174 | 4.09 |
| 3 | clear-threshold12 | 2475.6 / 2784.9 / 5625.5 | 3.1 / 7.6 / 12.8 | 2845.20 | 1,054 | 0.168 | 4.19 |
| 3 | threshold12 | 2348.0 / 2864.7 / 5331.9 | 3.0 / 7.7 / 14.2 | 1736.88 | 1,727 | 0.156 | 4.17 |
| 16 | current | 2695.6 / 5140.6 / 9485.9 | 1.8 / 6.7 / 11.9 | 3238.16 | 4,941 | 0.359 | 9.20 |
| 16 | clear | 2674.2 / 5202.2 / 16355.0 | 1.8 / 6.6 / 11.8 | 3167.35 | 5,052 | 0.353 | 9.13 |
| 16 | clear-threshold12 | 2659.4 / 5127.5 / 10044.2 | 1.8 / 6.8 / 12.5 | 3219.10 | 4,970 | 0.371 | 9.21 |
| 16 | threshold12 | 2625.0 / 4946.2 / 9690.3 | 1.8 / 6.6 / 11.8 | 3159.09 | 5,065 | 0.378 | 9.25 |

At 16 clients the higher threshold finished in 3.159 s versus 3.238 s
for the control. Its p99 rose from 9.486 to 9.690 ms. Combining the
changes also raised p99, and cleanup alone reached 16.355 ms. The
three-client groups stayed below both private-wait thresholds.
Three-client whole-case results ranged from roughly 0.6 to 3.6 s on
the same binary. The timing difference in this cell cannot be
attributed to the threshold. The paired NVMe matrix is still needed
to choose a change.
