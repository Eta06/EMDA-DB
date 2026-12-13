# Durable TLS PUTs and Linux sync calls

The four-client workload averaged two writes per sync on both engines.
This supports testing whether concurrent writes can share more syncs.
The single writer already needs only one sync per write. No commit policy
or durability setting changed in this experiment.

The [filtered trace](filtered.jsonl) below used two untraced controls around
two traced runs in each cell. Rates are arithmetic means within each pair.
The last column measures the union of fsync intervals in the traced write
windows divided by total traced wall time.

| Profile | Writers | Control PUT/s | Traced PUT/s | fsync counts | PUTs per sync | fsync wall share |
| --- | ---: | ---: | ---: | --- | ---: | ---: |
| Ordinary | 1 | 884 | 743 | 512, 512 | 1.000 | 69.8% |
| Economy | 1 | 885 | 612 | 512, 512 | 1.000 | 66.7% |
| Ordinary | 4 | 1796 | 1341 | 1023, 1024 | 2.001 | 67.6% |
| Economy | 4 | 1947 | 1804 | 1024, 1024 | 2.000 | 74.9% |

The [first series](timings.jsonl) used the same trace selection without
kernel filtering. It reduced throughput by 35–50%. With kernel filtering
the reduction was 7–31%. Counts were similar in both series. The measured
wall shares include tracing overhead and scheduling. They cannot separate
device time from filesystem work or estimate untraced request latency.
Neither series measures mixed traffic, arrival lag or the precise time
of an ACK relative to a sync. A subsequent performance comparison must
use untraced runs and report tail latencies.

## Reproduction

Use the [equal-budget checkout and binary](../2026-12-13-equal-budget-kv/README.md)
at 5bde56bc on Linux x86-64. Put the same executable at measured-server
in the disposable export root. Copy trace.py there and use a disk-backed
directory. Use Debian bookworm strace 6.1-0.1 and libunwind8 1.6.2-3
extracted with dpkg-deb -x into trace-tools. Both server and client use
the pinned images from docker_lab.py and isolated loopback. The tracer
launches only the temporary test server. No host service is traced.
The original runs differed by the strace flag now selected by --filtered.

```sh
python3 -B trace.py > timings.jsonl
python3 -B trace.py --filtered > filtered.jsonl
python3 -B stats.py timings.jsonl filtered.jsonl
```

Each lane writes 512 distinct 64-byte values over its own persistent TLS
session after a warm-up and a barrier. After all writers finish, every
lane reads back its exact values. All 40,960 writes across the 32 trials
matched. The trace captures calls beginning in the client write window
using the shared host clock. Each traced run had matching fsetxattr and
fsync counts and no fdatasync calls. No restart or power loss was tested.
