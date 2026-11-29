# Commit leader buffer allocation

The ordinary store's commit leader takes the first 64 queued entries at
most. The old path allocated a 64-entry buffer on every flush. The new
path collects the actual queued prefix under the same lock. The order,
upper bound, synchronization and acknowledgement are unchanged.

The Apple M6/APFS paired workload used the same allocation instrument as
the [pending-key comparison](../2026-11-29-commit-pending-keys/README.md).
It counts requested allocation and reallocation bytes during the write
phase. Reopen and verification occur after counting. Each case ran three
times per binary. Values are median cumulative bytes requested by the
allocator.

| Clients | Writes per client | Before | After |
| ---: | --- | ---: | ---: |
| 1 | 1 one-row commit | 11,482 | 5,722 |
| 1 | 1,000 separate commits | 9,424,230 | 3,664,230 |
| 1 | 1 atomic 1,000-row batch | 2,172,832 | 2,167,072 |

The one-client path uses the same number of allocation calls. It saves
5,760 requested bytes per flush. The three-client data includes variable
group sizes and is available in the archive. Cumulative requested bytes
describe allocator work and do not measure peak RSS or sustained CPU.
Each process reopened the store and checked every ID and value.

The baseline engine was `d1568f3d`. Changes from that revision through
`358f0cda` in the candidate source affect the server and do not enter the
embedded SQL workload. The [evidence archive](raw-results.tar.gz)
contains source, the engine patch, both executable hashes, allocation
counts and reopen verification.
