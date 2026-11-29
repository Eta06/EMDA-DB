# Exact primary-key range observations during SQL writes

SQL now passes the planned upper primary-key bound into the
document visit and its transaction read set. The same bound encoding
serves range counts and scans. The exclusive storage endpoint
can include the exact SQL endpoint without admitting greater keys.
A write at an included endpoint still conflicts and a scan still
detects phantoms inside its interval.

## Sixteen-client correctness check

The baseline is the `v0.3.0` tag at `9e6c51d4`. The candidate
uses the corresponding bound fix in `4580fee0`.
Both are locked Linux aarch64 release builds using `server,packed-sql`.
A guest ext4 fixture has 4,096 projected rows and about 30 MiB
of canonical history. Four authenticated writers commit
16-row batches to disjoint ranges while 12 readers verify
grouped totals over hybrid TLS. The build order is baseline then
candidate. Each build runs four fresh fixtures.

| Outcome across four fixtures | Tagged baseline | Exact read ranges |
| --- | ---: | ---: |
| Acknowledged write batches | 512 | 512 |
| Definite write conflicts, retried | 359 | 0 |
| Successful reads | 4,356 | 4,361 |
| Definite read conflicts | 252 | 247 |
| Verified row values after restart | 16,384 | 16,384 |

Only definite conflict or busy responses can be retried in the
fixture. The query oracle checks that each successful read sees
complete batches and that observed counts never decrease for one
reader. Every row is checked independently after restart. This
comparison measures correctness and retry counts under this workload.

A deterministic integration test first reproduced a false conflict
with the tagged code. On both ordinary and checkpoint stores, the
new test checks that a concurrent update at the exclusive upper
bound can commit, while an update at an included endpoint
invalidates the original transaction.

## Reproduction

Build both revisions using
`cargo build --release --locked --features server,packed-sql --bin emda-server`.
Extract the [raw archive](raw-results.tar.gz) and run the same probe
against each binary from the repository root with an empty ext4 fixture
directory.

```sh
EMDA_PACKED_PADDING_COMMITS=160 PYTHONPATH=sdk/python:. python3 /path/to/scale_smoke.py \
  /path/to/emda-server /path/to/empty-fixture-directory
```
