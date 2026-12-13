# Batched KV during rolling upgrades

[0.7.0](0.7.0.log), [0.8.0](0.8.0.log) and [0.9.0](0.9.0.log)
each passed 12 worker/path/profile cases with current Python, Node and
Rust clients. For each baseline the two profiles use the released or
candidate worker, either directly or through released or candidate
Harbor ingress. The eight cases involving any old server component
reject the operation and retire the session. The other four preserve
input order, duplicate binary values, missing keys and empty values
and continue reading on that session. Each log also covers both
Python/Node SDK generations and six storage steps including rollback.

Follow the [upgrade drill](../../../docs/UPGRADE_DRILL.md#batched-kv-and-mixed-versions)
once per version. The server and SDK candidate sources were at
`a591b0b32a91d2abbc79c8b7617fe8981a21a5ab`. Use this report's matrix
and Rust probe. Baselines were built from the tagged sources at
`aad4bbdd`, `09d5af8e`, and `dc6ed8e4` respectively. Each log records
the released-source and candidate binary SHA-256 in that order. The
candidate still advertises 0.9.0, so version text alone cannot distinguish
these builds. Probe SHA-256:
`51288d04904e86eadade22c6274e4ede3ad8147fe969d9c8313fa6039e8a8760`.

Local macOS arm64 debug builds with rustc 1.100.0,
`cargo build --locked --features server,packed-sql --bin emda-server`,
debug information and incremental builds disabled, Python 3.15.2,
Node 24.19.0. The relay uses fixed loopback workers and ephemeral TLS
credentials. This run does not exercise the packaged Linux archive,
live worker moves, or earlier Rust libraries.
