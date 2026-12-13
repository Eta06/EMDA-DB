# Python SDK on the extracted Linux server

All [70 cases](cases.txt) passed without skips on Atlas x86-64. The
[run summary](run.txt) records SHA-256 digests, Python version and test
count. The case list and summary are extracts from verbose unittest
output. Server diagnostic lines are omitted.

The source for the server, package inputs and Python SDK was
`591d87498da8606ab8b771c1923d5d9e35a52810`. The two test runner files
were added separately for this rehearsal. The unsigned archive uses
the development checkout's 0.9.0 version string. It differs from the
published 0.9.0 release.

The build used the [pinned Rust image and release features](../2026-12-14-delta-publish/build.sh).
The release packager built and verified the archive against locked Cargo
metadata. After extraction, cmp matched the executable to the build.
Only the extracted server, scripts, Python SDK and Harbor deployment
files were mounted read-only for the tests. The Python container used
two CPUs, 512 MiB, no external network and image
`python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d`.

For the [release replay](../../../docs/LINUX_RELEASE.md), run from the
repository root with EMDA_SERVER set to the absolute extracted path.

```sh
python3.15 -B -m scripts.check_packaged_sdk
```

Coverage includes offline frame validation and live TLS, concurrent
atomic reads and writes, scoped refusals, restart, reclaim, shard loss
and Harbor grants. Repeat against the final candidate. This run does
not establish signed provenance, upgrade compatibility or power-loss
durability.
