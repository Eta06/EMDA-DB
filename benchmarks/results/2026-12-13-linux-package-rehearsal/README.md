# Linux package rehearsal at 009477df

On Atlas x86-64, the server extracted from the experimental archive matched
the release-mode build byte for byte. Its manifest still says 0.9.0.
Keep this archive separate from the published 0.9.0 with the same filename.

| Item | SHA-256 |
| --- | --- |
| Experimental archive | `31717fed2e99b0abb949c3038d1fa0234dc7c843ca459c3afb4a5108a02eba71` |
| Extracted server | `8fb3ccbc5ad63bfebebdbc5a4f9e8fb9db2a1e78a41e556562c0a0f1e8c9dadc` |

[Recovery output](verify.log) covers published Linux archives 0.8.0 and
0.9.0. For each, both the crash upgrade and candidate ACK observer passed,
as did reopening with the old reader after upgrade and reclaim, and
rollback to the preserved generation. The two profiles, two worker
versions and three routes (direct, old ingress, new ingress) gave 12
batch cases per baseline. Current Python, Node and Rust clients passed
all eight supported cases across the two baselines and handled the 16
expected rejections. No old component silently split a batch.

Encrypted archives from each release and from the candidate restored on
the candidate. All four file digests per set matched across phases. Each
set passed six negative checks for wrong keys and damaged content.

[Additional output](extra.log) records two SQL scope tests, 25 Node tests,
45 Python tests, the P-256 and ML-DSA-65 identity pilot and the Harbor
transfer drill. All eight projects ended at generation 3 on alpha with
a ready route. The pilot and transfer tests deliberately induce connection
failures. The shared test container reported zero OOM events. Its peak
covers multiple programs and cannot estimate a single worker's RAM.

## Repeat

Use source `009477df6a758b627d3560bc4e5709114ece79b8` under
`/lab/candidate`. Run [build.sh](build.sh) there in a Rust Bookworm
build environment (rustc 1.100.0 here). Put the two published archives in
`/lab` as `0.8.0.tar.gz` and `0.9.0.tar.gz`. Check the first two
[digests](checks) against the release workflow. Use Git history with
both released SDK trees and tags. This run staged just the required Git
objects and local refs for SDK extraction. It did not verify remote tag
signatures. The last two digests identify local tooling. With a full
clone and installed Node, replace the checks command in verify.sh with
`head -2 checks | sha256sum -c -` and link Node as `/lab/tools/node`.

Run [verify.sh](verify.sh) and [extra.sh](extra.sh) via sh from
`/lab/candidate` in separate containers with read-only lab mounts,
private writable /tmp, loopback only, two CPUs, 512 MiB each, no swap
and MALLOC_ARENA_MAX=2. Runtime here was Python 3.15.3, OpenSSL 3.5.10
and Node 24.19.0. The captured logs contain temporary filenames.

This same-host rehearsal does not qualify cross-host recovery, physical
power loss, deployed trust chains, release provenance or the final RC.
