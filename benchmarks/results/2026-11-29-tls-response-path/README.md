# Hybrid TLS response path

Paired tests on Apple M6 with macOS 27.0 and APFS used the
[SQL service resource driver](../2026-11-29-sql-service-resources/README.md).
The baseline server code is the release built at `4bf5d950`, unchanged
in `1e7fe029`. The test alternated the order of baseline and candidate in
four pairs for each candidate. The two candidates were measured independently.

The framing candidate serializes the existing result directly into the
bounded wire buffer, with four bytes reserved for the length prefix.
It sends the prefix and JSON through one write instead of constructing a
second JSON value and submitting the header separately. This preserves the
256 KiB payload limit, including the exact limit and one-byte-over cases.

The handler reuse experiment kept up to four idle handlers for 500 ms.
It passed admission, idle expiry and admitted-write shutdown checks. The
median paired server CPU change for 1,000 status calls per client was
−3.81% with one client and −4.13% with three. With one-row durable commits,
server CPU changed by +1.36% and +4.60%, and elapsed time by +5.35% and
+1.18%. The handler reuse change was dropped.

Each write case checked all rows after restarting the server. Status calls
verified the expected open project state. The transport used a new
authenticated hybrid TLS connection per request.

## Framing candidate

The isolated framing instrument counted only allocator requests made by
response serialization and framing. Both runs received the same result
and wrote to an already allocated sink. The instrument verified byte-for-byte
equality. Its write count describes calls to the supplied writer.

| Response | Allocation calls before → after | Requested bytes before → after | Write calls before → after |
| --- | ---: | ---: | ---: |
| One inserted row | 11 → 5 | 1,410 → 124 | 2 → 1 |
| 128 rows with a text column | 279 → 13 | 57,702 → 32,764 | 2 → 1 |

The end-to-end data shows median paired changes for 1,000 requests per
client.

| Workload | Clients | Server CPU | Elapsed wall time |
| --- | ---: | ---: | ---: |
| Authenticated status | 1 | −0.45% | −0.18% |
| Authenticated status | 3 | −2.15% | −2.79% |
| Durable single-row inserts | 1 | −2.20% | −5.86% |
| Durable single-row inserts | 3 | +6.33% | −0.04% |

The three-client durable CPU samples varied by run. The median absolute
CPU time was 4,122 ms before and 4,131 ms after. These end-to-end repeats
show mixed CPU results. The shipped change is supported by the measured
allocation and write-call reductions.

The [raw evidence](raw-results.tar.gz) includes both paired experiments,
their exact patches and executable hashes, the handler lifecycle probe,
and the framing allocation instrument and output.
