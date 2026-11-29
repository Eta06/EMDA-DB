# Request CPU accounting for projects in a shared worker

With `measure_request_cpu` enabled for a project, the worker samples
CPU on the handler thread after admission and before the handler returns.
The project's admin can read the accumulated CPU time and sample count
through `project_usage`. Sampling leaves shared process-wide memory and
CPU totals private. The [configuration guide](../../../docs/SELF_HOSTED_SERVER.md#request-cpu-by-project)
describes the scope and fields.

A two-project TLS test sent 16 requests to one project. That project's
counter advanced by 16 while the other stayed at zero. The server rejected cross-project
credentials and denied usage sampling to a read-only credential. Repeated metering requests left the counters unchanged.
The unchanged default response and dedicated-worker resource tests
also passed. Linux and macOS each passed all 43 server and service tests.

## Cost of sampling on Apple M6

The same release executable ran with the option off and on. Six pairs
alternated order for each client count. Each client made 150 separate
one-row durable SQL commits, using a fresh hybrid TLS connection and
P-256 certificate for every request. Each run verified every committed
row after reopening the store. All 30,600 rows matched expectations.
Counters covered every one of the 15,300 requests with sampling enabled.

| Clients | Wall ms, off → on | Process CPU ms, off → on | Pooled request p95 ms, off → on | Sampled project CPU ms, enabled |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 777.3 → 761.9 | 70.7 → 68.3 | 6.109 → 6.047 | 24.4 |
| 16 | 1,102.6 → 1,121.2 | 579.7 → 617.7 | 8.774 → 8.881 | 112.5 |

The wall, process CPU, and sampled CPU columns show medians across six
runs per condition. At 16 clients the sampled runs used about 6.6% more
process CPU, with about 1.7% more wall time. At one client the medians
were lower with sampling enabled. The cost comparison includes normal
run variation. Project CPU covers handler work only and uses a narrower
scope than process CPU.

The [raw archive](raw-results.tar.gz) contains binary hashes, the patch,
platform records, the timed runs, and both service test logs. Reproduce
a single enabled run with the following command on macOS.

```sh
PYTHONPATH=sdk/python python3.15 -m scripts.benchmarks.emda_sql_service_resources \
  target/release/emda-server --certificate-key p256 --clients 16 \
  --single-row-requests 150 --request-cpu
```
