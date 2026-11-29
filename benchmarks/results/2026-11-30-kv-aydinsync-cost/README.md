# Durable KV sync intervals on AydinServer

The embedded fixture used Linux x86 on two vCPUs, ext4 on a virtio
disk, and the same EMDA control and SQLite 3.54.1 executable from the
[Atlas comparison](../2026-11-30-kv-atlas-matched/README.md). SQLite
used WAL/FULL. EMDA waited for the log and independent boundary
syncs. Each client wrote and immediately read 1,000 distinct keys.

The probe wraps the real libc sync functions and times their calls
with a monotonic clock. It classifies the descriptor after the sync
returns and emits its samples during process exit. The EMDA interval
starts at the first sync in the pair and ends when both finish.
The SQLite interval measures one WAL sync. The intervals do not
include application queueing and have different sample counts per
engine. The controls ran with the same binary and the probe absent.

The first attempt stopped at SQLite's 15-second busy timeout after
14 successful reopen checks. The repeat used the same executables
with a 120-second lock timeout and verified 228,000 exact pairs in
all 24 cases. Timed requests include any lock waiting. No samples
from the stopped attempt enter the results below.

| Clients | Engine | Control write p50 / p95 / p99 (ms) | Probed write p50 (ms) | Sync interval p50 (ms) | Control window (s) | Control keys/s | Control RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | emda | 2.538 / 4.262 / 7.376 | 2.519 | 2.435 | 2.965 | 1,012 | 4.14 |
| 3 | sqlite | 5.139 / 7.528 / 36.151 | 5.105 | 5.043 | 17.544 | 171 | 5.54 |
| 16 | emda | 2.618 / 5.135 / 13.806 | 2.715 | 2.504 | 3.257 | 4,912 | 9.24 |
| 16 | sqlite | 5.085 / 33.357 / 441.855 | 5.105 | 5.027 | 100.271 | 160 | 10.17 |


The median sync intervals were roughly 2.4–2.5 ms for EMDA and
5.0 ms for SQLite on this host. Their magnitudes track the respective
write medians. At 16 clients, EMDA's median log-start lag was about
10.5 µs. Host and timing-method differences limit comparison to the
traced AtlasServer intervals. The [Pi follow-up](../2026-11-30-kv-pi-sync-cost/README.md)
measures the two original client counts on NVMe. The original Pi p50
targets remain open.

The table uses the median of each per-round percentile. The probe
records sync and request timings and peak process RSS. It does not
capture CPU time. [Summary](summary.json) includes both modes'
resources, per-round results and interval tails. The
[raw archive](raw-results.tar.gz) has the raw timing records,
source, commands and both attempt logs.
