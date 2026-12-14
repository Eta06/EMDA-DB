# Historical fold and stopped-log upgrade checks

The unsigned Linux x86-64 development package at `de992a87` passed both
published baselines. It still reports 0.9.0. See [build metadata](BUILD-INFO.json)
and [archive pins](pins) to distinguish it from the release. Packaging the
same executable twice yielded identical archives and checksum lists.
The build SSH client stalled after the remote build finished and was
closed after a separate connection confirmed both comparisons and hashes.

The [0.9.0 fixture generator](../../../tests/fixtures/fold-damage-v09/README.md)
reproduced a fold over a deliberately corrupted obsolete record on macOS
arm64. Repeating the same procedure on de992a87 stopped at the fold with
InvalidData (folded runs do not match the log prefix). The installed Linux
binary rejected the old log with a record checksum error even with a
matching file digest. The driver compared files before and after refusal.

| Baseline | Linux SDK and storage | Linux recovery | macOS debug SDK and storage |
| --- | --- | --- | --- |
| 0.8.0 | [pass](matrix-0.8.0.log) | [pass](recovery-0.8.0.log) | [pass](mac-0.8.0.log) |
| 0.9.0 | [pass](matrix-0.9.0.log) | [pass](recovery-0.9.0.log) | [pass](mac-0.9.0.log) |

Each matrix checked both profiles through direct, old ingress and new
ingress routes with old and current workers. All six storage phases per
baseline passed, including old readers after upgrade and reclaim and
rollback to a preserved generation. Each phase checked three stopped logs
and verified the generation manifest again. Recovery included process
kills and same-host encrypted restores with six negative cases per baseline.
These tests do not establish historical freshness or physical power-loss
safety. Repeat against the signed candidate.

## Reproduction

Use the [atomic upgrade procedure](../2026-12-14-atomic-upgrade/README.md)
with de992a87, rustc 1.100.0, and the pinned images from that directory.
After build.sh and before run.sh matrix, copy this revision's
`tests/fixtures/fold-damage-v09` and `scripts/sdk_upgrade_matrix.py`
(SHA-256 `ef820d558975c3e2b3bf767123275cf268bd03df5c788e386711e6cd83fb6a70`)
into the export. Run unpack.sh, run.sh matrix and run.sh recovery.
The Linux Rust client probe SHA-256 was
`3778bf5cca2bd3264bb1d5c1f7fdb3535ed28b513f4a24c6cede9417e0a7c44a`.
Use the same matrix command on macOS with local debug builds.
