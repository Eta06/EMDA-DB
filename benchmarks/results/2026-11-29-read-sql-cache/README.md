# Prepared syntax reuse on the SQL read endpoint

The explicit `sql_read` endpoint retains one short, successful parsed
statement per open project. The cache keys on exact SQL text and accepts
at most 512 source bytes. Reading the cache never opens a sleeping
project. The cache is released with the project stores. Each call still
authorizes the statement against the current credential, checks the
current arguments, and executes using fresh transaction state.

In an isolated allocation trial, parsing the benchmark query 1,000 times
made 125,000 allocation or reallocation calls and requested 7,998,000
cumulative bytes. Taking and releasing 1,000 references to the already
parsed syntax required zero allocator calls. The trial excludes initial
cache population, SQL binding, execution, transport and results.

## Hybrid TLS comparison

The baseline server was `5a45405c`. The matched fixtures ran on Apple
M6, macOS 27.0 and APFS, alternating candidate order. The read fixture
grouped a parameterized join of a 64-row table with itself, then checked
every group and aggregate for every request. It exercised a repeated
statement and an alternating exact-text control. The alternating
three-client case can still have hits when clients overlap.

The first trial also cached the ordinary SQL endpoint. That version
showed a durable-write regression and was dropped. The final change
looks up and retains parsed statements only on `sql_read`. The
separate durable-write control used the regular SQL endpoint, including
1,000 individual commits and 64-row atomic requests.

Scoped service tests first populated the cache with an unrestricted
credential. They then verified the same exact text was rejected for a
private table and returned only authorized rows for a row-filtered table.
The lifecycle test checked the cached reference was released when the
project returned to sleep.

| 1,000 requests per client | Clients | Median paired server CPU change | Median paired elapsed change |
| --- | ---: | ---: | ---: |
| Repeated read | 1 | −0.56% | +4.60% |
| Repeated read | 3 | −1.53% | −0.65% |
| Alternating read texts | 1 | −0.10% | −0.34% |
| Alternating read texts | 3 | −0.38% | −0.25% |
| Regular SQL one-row commit control | 1 | −1.34% | −10.08% |
| Regular SQL one-row commit control | 3 | +5.62% | +0.50% |

The final comparison verified 64,008 read responses and reopened
25,560 written rows across both binaries. The TLS data shows mixed
elapsed time and small read CPU changes. The allocation reduction is
isolated to the parser on a cache hit.

The [raw evidence archive](raw-results.tar.gz) includes the first trial,
the final read-only and write-control samples, both patches, binary
hashes and the parser allocation instrument. To rerun the read
workload, use `PYTHONPATH=.:sdk/python python3 repeated_reads.py
<server-binary>` from the repository root after extracting the runner.
