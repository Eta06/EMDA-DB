# SQL policy checks before Harbor routing

Across both profiles, ingress 15501998 opened 3,200 worker connections for
3,200 timed forbidden statements. Ingress 8aa76fab opened zero. Every
authorized request still reached the worker. Both returned the same rows
or exact forbidden error. Longer allowed statements cost approximately
2.1 µs more ingress CPU per request in both profiles. The candidate used
more ingress CPU in all eight adjacent pairs for that shape in each profile.
The maximum increase in median process mean latency for allowed reads was
4.9 µs (0.74%). These are observations from one host.

Medians across eight processes per arm in µs per request, baseline → candidate.
Each p99 is computed per process before taking the median.

| Profile | Read | Mean latency | p99 latency | Ingress CPU | Worker CPU |
|---|---|---:|---:|---:|---:|
| Ordinary | Control | 659.4 → 659.2 | 771.2 → 784.9 | 104.4 → 104.0 | 320.6 → 320.8 |
| Ordinary | Filtered | 662.1 → 662.8 | 794.7 → 771.1 | 103.9 → 104.7 | 322.7 → 322.4 |
| Ordinary | Long | 662.9 → 667.8 | 783.0 → 775.8 | 104.3 → 106.4 | 323.6 → 323.4 |
| Ordinary | Denied | 658.4 → 54.8 | 769.5 → 68.5 | 104.2 → 9.3 | 318.8 → 0.0 |
| Economy | Control | 659.6 → 654.5 | 786.2 → 764.8 | 105.0 → 104.0 | 320.7 → 320.4 |
| Economy | Filtered | 662.0 → 663.1 | 776.1 → 788.9 | 104.1 → 104.8 | 322.6 → 323.1 |
| Economy | Long | 665.0 → 664.4 | 783.3 → 774.9 | 104.3 → 106.4 | 324.1 → 324.1 |
| Economy | Denied | 656.8 → 52.8 | 775.6 → 71.6 | 103.5 → 9.4 | 318.3 → 0.0 |

## Setup and limits

macOS arm64, rustc 1.100.0, Python 3.15. One fixed 8aa76fab worker,
16 successive ingress processes, order ABBA BAAB BAAB ABBA. Profile
order alternates each trial. A persistent client TLS session per cell
issues 12 warmups then 200 sequential timed sql_read calls. Each forwarded
call opens a separate TLS connection through the local Harbor Unix relay.
Both servers use the same disposable certificate and policy. Ingress
and worker process CPU includes user and system time, excluding the Python
relay and client. Connections count successful upstream socket opens.
No systemd, cold start, disk pressure, WAN, concurrent users or cost in
currency was measured.

The control and filtered queries select the same row by parameterized ID
using unscoped and tenant-filtered readers. The long predicate has twelve
OR terms matching both tenants before the filter. Denied reads target an
existing table outside the scope. Every response is checked outside the
latency timer. The timings include TLS exchange and Python client work.
The 25,600 timed calls are evenly divided among workloads, not weighted
to estimate a production request mix.

## Replay

Build 15501998 and 8aa76fab in separate source and Cargo target directories
using the command below. Save the executables as a and b in an absolute
scratch directory TMP. Distinct hashes are required. A preliminary build
that reused an existing binary was discarded before measurement. The final
probe checks expected connection counts in addition to the hashes.

    cargo build --offline --locked --release --features server,packed-sql --bin emda-server

From the current repository root on macOS with hybrid TLS available:

    python3.15 -B scripts/benchmarks/harbor_sql_grants.py "$TMP/a" "$TMP/b" "$TMP/b" > "$TMP/run.json"
    python3.15 -B benchmarks/results/2026-12-13-harbor-sql-grants/summary.py "$TMP/run.json"

The summary prints the number of adjacent pairs with a lower candidate
measurement in parentheses. The archived [report](results.json) includes
all measurements and binary SHA-256 digests.
