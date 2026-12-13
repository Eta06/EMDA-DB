# Linux pre-freeze failure checks

Atlas x86-64, engine `78cf1a17695d810d7212190b568ae5d9a38e251a` plus
[rc_durability.rs](../../../tests/rc_durability.rs) with SHA-256
`9919dcd8d6edcac2d6d4f26985655c1bce3c4006f58cb3fdd03afefed74e368c`.

[38 tests passed](linux.log) across commit processes (4), crash matrix
(4), file limits (4 + 6), metadata witness (18) and mixed recovery (2).
The spill test ignored by Cargo ran separately. [Both full-filesystem
tests passed](space.log), each on a fresh 8 MiB tmpfs with 64 inodes.
The spill probe refused open at zero and 256 KiB free, then reopened
after freeing space. The other probe covered V2 and V3. The test log
keeps test names and results. Temporary path prefixes were removed.

To repeat from a clean disposable source copy on Linux with Docker,
use the repository root and a fresh target directory. Preload the
Debian digest named in [space.sh](space.sh). This run used the local
bookworm-slim image, which differs from the CI runner image. Run only
the indicated probes in the isolated containers. Keep the bounded
tmpfs, read-only root and read-only binary mount.

```sh
scripts=benchmarks/results/2026-12-13-rc-faults
docker run --rm -i --cpus=2 -v "$PWD:/work" -w /work \
  -e CARGO_INCREMENTAL=0 -e CARGO_PROFILE_TEST_DEBUG=0 -e CARGO_PROFILE_DEV_DEBUG=0 \
  rust:1-bookworm bash -es < "$scripts/build.sh"
bash "$scripts/space.sh"
```

These debug tests leave the host kernel running. They do not exercise
physical power loss, a signed distribution build or real disk firmware.
