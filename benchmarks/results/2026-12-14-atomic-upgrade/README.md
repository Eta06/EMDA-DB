# Atomic writes across mixed versions

Development revision `4d329076`, with the Harbor transfer drill extended from
`7d975d2b`. The package retains the development version number 0.9.0.
It is unsigned and distinct from the published 0.9.0 baseline.

Each baseline supplies two workers (released or current) and three routes
(direct, released ingress, current ingress) on ordinary and economy. Each
of the twelve combinations runs Python, Node and Rust. In eight cases
the old worker or ingress must reject the operation with `invalid_request`
and retire the session. Four current paths must accept it. The probes
overwrite an existing key with binary bytes and insert an empty value.
Fresh point reads check that both keys changed together or neither changed.
This checks final state. It cannot detect a transient change later undone.

Each storage run includes seed, upgrade, old-reader reopen, reclaim,
old-reader reopen after reclaim and rollback. Rollback restores a preserved
pre-upgrade generation. It does not retain post-upgrade writes.

## macOS arm64

All 36 combinations passed against debug builds of 0.7.0, 0.8.0 and
0.9.0 with Python 3.15.2 and Node 24.19.0. See `mac-*.log` for the
released binary digests. The current debug server from `5425bed7` had
SHA-256 `8c8fdd09f430ff9e3dbc4a4e1892e9fd7a54e7c6f9b5dd9c14d6d8975fce30be`.
The Rust probe from `4d329076` had SHA-256
`ef69c3c29b377b4dc5a98300aa8258d1d8e2eceab8290addf0d9053b50f1a66a`.

```sh
python3.15 -B -W error scripts/sdk_upgrade_matrix.py "$OLD" "$CURRENT" \
  --released-version "$VERSION" --node "$NODE" --rust-client "$RUST_PROBE"
```

## Linux x86-64

The published 0.8.0 and 0.9.0 archives passed their pinned hashes.
Both matrix logs show 8 unchanged and 4 applied cases per baseline
plus all six storage phases. The two recovery logs cover killed writers,
observer restart, and encrypted restore on the same host with six negative
checks per baseline. SDK discovery passed 65 Python and 31 Node tests.
The first two tests in the SDK summary are separate SQL scope checks.
The [TLS log](tls.log) includes 50 package checks and the live chain,
management and worker rotation probes. These ran on loopback.

Reproduce in a disposable export of `4d329076` with these scripts at its
root, Docker and the pinned images available. Supply the published
archives as `0.8.0.tar.gz` and `0.9.0.tar.gz`, plus Node 24.19.0 as
`node` matching `old.pins`. Supply a Git pack `sdk.pack` containing
the two tagged commit objects, their root, sdk, python and node trees
and the blobs for sdk/python/emda_db.py and sdk/node/index.js. Write
the full source commit and its Unix commit time to `revision` and
`epoch`. Copy the final transfer script from this report's revision to
`atomic-transfer.py`. The original exported script runs in sdks.sh.

```sh
set -eu
sha256sum -c old.pins
sh build.sh
cp old.pins pins
sha256sum candidate.tar.gz >> pins
sh unpack.sh
sh run.sh matrix
sh run.sh recovery
sh sdks.sh
sh tls.sh
sh transfer.sh
```

[Build digests](linux.sha256) identify one compiled binary and its two
client probes. Packaging this build twice produced identical archives.
Independent rebuild reproducibility and release signatures are untested.

## Harbor transfer

Three consecutive isolated runs of the final drill passed on eight projects
each (four per profile). The same write-only session crossed both moves.
An unconfirmed claim rejected writes as unavailable. The destination denied
a batch whose last key lost its grant. Authorized writes remained possible.
After return, a fresh write immediately before worker SIGKILL survived
reopen and idle wake. Each run also checked overload and stalled replies.

Earlier attempts encountered an ambiguous response on an idle writer and
a busy reply instead of forbidden during concurrent package testing. Neither
was counted as a pass. With a one-second idle cap, the final drill checks
the returning grant immediately and uses a fresh connection for the crash
probe. It never retries an ambiguous write. The exact causes of those
earlier responses were not traced. The local provider cannot qualify actual
distributed fencing. Process loss leaves the kernel alive.
