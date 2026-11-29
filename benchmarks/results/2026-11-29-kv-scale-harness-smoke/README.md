# Exact verification smoke for larger KV fixtures

The [scaling flags](../../../docs/BENCHMARKS.md#durable-kv-against-version-pinned-competitors)
extend the matched runner while bounding the buffered input to
one request per client. This one-round smoke verified 72,000
keys in each batch case and 72 keys in each mixed case. It covered
the standard and preallocated EMDA paths, SQLite 3.54.1, LMDB
1.0.2 and Redis 8.12.0. The five engines and modes verified 360,360
key/value pairs after reopening or restarting. Local TCP Redis ran
on separate cores. The Rust example also passed macOS smoke checks
with bundled SQLite.

The smoke exercises preallocated log growth, Redis chunked exact
verification and a larger LMDB map. It checks the driver and fixture
dimensions. The larger performance matrix remains open. The
[summary](summary.json) and [raw archive](raw-results.tar.gz) record
exact counts, runtime versions, commands and source checksums.
