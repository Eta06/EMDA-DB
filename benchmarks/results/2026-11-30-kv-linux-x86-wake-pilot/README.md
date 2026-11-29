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
