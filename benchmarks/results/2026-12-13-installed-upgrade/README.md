# Linux installed upgrade and cross-host archive rehearsal

Clean source `c07758c60a2cd39da7bdda02d76d7985e20d1fa4`. The unsigned
development server still prints 0.9.0. Identify it by [BUILD-INFO.json](BUILD-INFO.json)
and the [archive pins](pins). The 0.9.0 baseline is the separate published
binary. No release was created.

## What passed

- Two packages of the same Linux executable matched byte for byte.
  [Build digest log](build-summary.log) and [inventory](dependencies.json)
  cover the binary, lock and 59 Linux normal/build crates. The inventory
  used offline mode. No new advisory query was made.
- Five fresh network-isolated containers each [installed](install.sh)
  the unpacked binary to /usr/local/bin and compared its mode and contents.
  The installed copy served both upgrade baselines, both recovery drills
  and the SDK suite. Mode and path checks preceded every test.
- [0.8.0](matrix-0.8.0.log) and [0.9.0](matrix-0.9.0.log) covered 24
  worker, route and profile combinations. Python, Node and Rust batch
  reads succeeded on the new worker directly and through new ingress.
  Every combination with an old ingress or worker rejected them. Both
  old readers reopened upgraded and reclaimed stores. Both rollbacks passed.
- [0.8 recovery](recovery-0.8.0.log) and [0.9 recovery](recovery-0.9.0.log)
  preserved the original generations. For ordinary and economy the final
  observed revision 3 survived SIGKILL. Each older server's encrypted
  archive restored on Linux and six invalid restore attempts were refused.
- The [Linux](linux-create.json) and [macOS](mac-create.json) archives
  passed [Mac verification](mac-verify.json) and [Linux verification](linux-verify.json)
  respectively. Each destination matched the four source file hashes and
  refused six damaged archive or wrong key cases. The Mac restore selected
  a new V2 witness. The Mac executable was a separate arm64 release build.
- [SDK run](sdks.log) passed 52 Python, 25 Node and two SQL scope tests.
  Both Harbor runs verified eight tenants over five worker generations
  each, including a retained session across transfers. The separate
  [pressure run](pressure.json) used the unpacked executable and verified
  193 acknowledged writes and 143 busy refusals, all refusals confined to
  the overloaded tenant in each round. Both stalled readers recovered.
  Neither Harbor run reported an OOM event.

## Reproduction and limits

Run `sha256sum -c checks` and `python3 check.py` here to replay the log
checks. For a live run use a private empty Linux lab and the source
revision above. Export Cargo.toml, Cargo.lock, src, examples, scripts,
sdk/python, sdk/node, tests/fixtures, docs/LINUX_RELEASE.md, deploy/harbor,
LICENSE and NOTICE. Copy revision, epoch and the shell scripts here.
Use [build.sh](build.sh) with the pinned Rust image. Independently verify
the resulting package using the source checkout and Cargo metadata.
Supply the two published archives and Node executable matching pins.
Generate sdk.pack from the trusted tags with the [export script](../2026-12-13-package-skew/export.sh)
in a clean checkout. Use the [unpack script](../2026-12-13-package-skew/unpack.sh)
after verifying all four digests. Local rebuilds can differ. Record the
new digests separately and review the checks against the new artifacts.

Run `sh run.sh recovery`, then `sh run.sh matrix`. In parallel run
`sh sdks.sh`, then [pressure.sh](../2026-12-13-package-skew/pressure.sh).
The pinned Python image used two CPUs and 512 MiB with no extra swap per
container. For the separate cross-host drill build the macOS server with
`cargo build --locked --release --features server,packed-sql --bin emda-server`.
Use scripts/cross_host_restore.py create with private mac-archives and mac-key
paths. Copy both privately to cross/ in the Linux lab. Run [linux-cross.sh](linux-cross.sh),
then verify linux-archives with linux-key on the Mac using the same Python
script and `--new-witness v2`. Keep all test keys out of the reports.

This is a disposable container install on Atlas x86-64. Signed RC provenance,
clean supported OS installations, independent ownership fencing and physical
power cuts remain open. The checks here cannot attest the released artifacts.
