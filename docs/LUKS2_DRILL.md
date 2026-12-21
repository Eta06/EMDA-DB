# LUKS2 project volume drill

[`luks2_project_volume.sh`](../scripts/tests/luks2_project_volume.sh) exercises
active stores, encrypted backup and restore on a throwaway LUKS2 volume: first
with the ordinary profile, then with natively encrypted ordinary stores
(`store_key_file`), then with the economy profile. It
creates a 48 MiB image, loop device, mapper and ext4 mount under
`/tmp/emda-luks2.*`.

## Linux evidence

On 2026-12-21 the draft Linux ARM64 RC1 binary passed all three storage
passes on a disposable Ubuntu guest with OpenSSL 4.0.3.
[The log](../benchmarks/results/2026-12-21-rc1-review/strict-luks.log)
includes the expected interrupted restores. Set `EMDA_LUKS_STRICT_TLS=1`
on the normal invocation to require hybrid key exchange and probe each
listener with OpenSSL. All 17 listeners accepted the single offered
X25519MLKEM768 group with TLS_AES_256_GCM_SHA384 and refused X25519
alone with a handshake failure. These probes use separate connections
from the Python storage operations.

The [guarded rebuild run](../benchmarks/results/2026-12-14-luks2/linux.log)
used a disposable ARM64 Lima guest and the source at `a29a467b` plus
the rebuild and drill changes identified by SHA-256 in the log.
All three passes completed with a debug server built using
`CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0 cargo build --locked --features server,packed-sql --bin emda-server`.
The incorrect UUID left the project fingerprint unchanged. The matching UUID
allowed rebuilding and reopening. Both file-size interruptions were expected.
The guest retained no drill mapper, loop association or scratch directory.
Repeat on the signed candidate.

The [extended ARM64 run](../benchmarks/results/2026-12-13-luks2/native-linux.log)
passed all three sequences on ext4 over a real dm-crypt mapping in a
disposable Lima guest. The executable came from a clean export of
`1b917b1a` built with `CARGO_INCREMENTAL=0 cargo build --offline --release --locked --features server,packed-sql --bin emda-server`.
The log pins the script and binary hashes. The two expected SIGXFSZ
events interrupted data and SQL restores before publication. Neither
partial stage was activated. Restoring with the wrong destination key
succeeded, then the separate service-key check rejected that copy.
The test also passed after unmounting and remounting during cold wake.
The mapper, loop association and temporary directory were gone afterward.

Use only disposable credentials. Linux may send crash metadata to a pipe
handler even with a zero core limit. The drill excludes memory mappings
from the interrupted children's core dumps. The guest reported “core
dumped” twice with Apport configured. No new files were found under
`/var/crash`, `/var/lib/systemd/coredump` or as `core*` in the build directory.

The earlier two-profile run predates native encryption coverage.

Both profiles passed on an isolated Lima ARM64 guest with a real dm-crypt
mapping and ext4. The [release profile log](../benchmarks/results/2026-12-13-luks2/linux.log)
records tool versions and SHA-256 digests of the script (copied as
`drill.sh`) and executable. The server was built from a clean archive of
`7e479c57` with `CARGO_INCREMENTAL=0 cargo build --release --locked --features server,packed-sql --bin emda-server`.
The wrong-passphrase diagnostic is expected. The run exited zero, and
the mapper, loop association and scratch directory were absent afterward.
An earlier debug build also passed. Repeat on the signed Linux candidate
before closing [cryptography qualification](CRYPTO_QUALIFICATION.md).

## Run

Use an authorized, disposable Linux host. It needs passwordless `sudo`,
dm-crypt, loop devices, cryptsetup, ext4 tools, util-linux, GNU coreutils,
OpenSSL and Python 3 with TLS 1.3.

```sh
set -o pipefail
scripts/tests/luks2_project_volume.sh /path/to/emda-server 2>&1 | tee luks2-drill.log
```

A pass ends with `LUKS2 project volume verification passed` and a zero exit
status. With `tee`, read the script's status from the shell, for example with
`set -o pipefail`. The log starts with the binary digest and version, kernel,
cryptsetup version and mount details; keep it with the result.

## What it checks

| Step | Required outcome |
| --- | --- |
| Configured UUID differs from the volume | Startup and maintenance refuse; no log or archive directory is created |
| Write KV, document and SQL data | Exact content reads back |
| `project-maintenance` backup of `data` and `sql` | Private archives on the mapper device, without either plaintext marker |
| Write after the backup, then lock | Startup and restore refuse; the mount point stays empty |
| Locked volume | Wrong LUKS2 key is rejected; neither marker appears anywhere in the scratch directory, including the raw image |
| Unlock and reopen | The later writes are intact |
| Restore with a wrong or absent archive key | Nothing is published; live logs, witnesses and archives are unchanged |
| Restore with the correct key | Restored stores are private and on the mapper device; live stores and archives are still unchanged |
| Activate by renaming the stores, then reopen | Exactly the backed-up content; later writes are gone |
| Write, lock, unlock and reopen | Restored and new content persist; the raw image still lacks the markers |
| End of run | No LUKS2, archive or store key bytes are on the volume |

### Native store encryption

The same project then gets fresh ordinary stores with `store_key_file` set. For
every refusal while the volume is mounted, the drill compares all project
entries before and after, as in the economy pass.

| Step | Required outcome |
| --- | --- |
| Set a store key on plaintext stores | Refused; the stores are not converted |
| Write KV, document and SQL data | Exact content reads back; neither marker is in the store files on the unlocked volume |
| Start or back up with a wrong, missing or unconfigured store key | Refused before `READY`; no archive is written |
| Write after the backup, then lock | Startup and restore refuse; the mount point stays empty; neither marker is outside the volume |
| Restore with a missing store key, or a wrong or missing archive key | Refused; nothing is published |
| Restore with the recovery directory replaced by a symlink, or covered by a mount, from another filesystem | Refused; nothing is written there |
| Kill each restore while it writes the staged log | One private, partial stage remains on the mapper device, without plaintext or a witness; nothing is published; it does not open with the right key; live stores and archives are unchanged |
| Retry beside the abandoned stage | The restore succeeds; the live stores still hold the later writes |
| Restore with the wrong store key | It succeeds, because a restore seals the store with any key it is given. Opening it with the service key before activation refuses |
| Restore with the right store key | Private and on the mapper device; opens with the right key only; live stores and archives are unchanged |
| Cold wake with a wrong store key | The server starts with the project closed; requests return `unavailable`; nothing on the volume changes. A missing key refuses startup |
| Activate, wake, write and go idle | Exactly the backed-up content, then the new writes |
| Wake with the volume unmounted | Requests return `unavailable`; the mount point stays empty |
| Mount again and wake the same server | Restored and new content are intact |
| Lock, unlock and reopen | The content persists; neither marker is outside the volume or in the store files |

The kill is a 1 KiB file-size limit, so the kernel ends the process with
`SIGXFSZ` at a fixed point and no cleanup runs. The check before activation uses
the generic `encrypted-backup` command. That command does not check the project
volume.

### Economy profile

The same project then switches to `economy_data_bytes` with documents and SQL
enabled. KV, documents and SQL share one log, so there is one archive, backed
up and restored as the `data` store. After activation,
[`rebuild-economy-data`](../deploy/harbor/README.md#restore-economy-data-from-an-encrypted-backup)
creates the checkpoint selection economy mode needs.

For every refusal while the volume is mounted, the drill compares all project
entries before and after: inode, mode, owner, links, content and extended
attributes.

| Step | Required outcome |
| --- | --- |
| Start the economy profile on ordinary stores | Refused; the ordinary stores are not converted |
| Write all three models to fresh stores and back up | Exact content reads back; `sql/` stays empty; the archive is private, on the mapper device and has neither marker |
| Write after the backup, then lock | Startup, restore and rebuild refuse; the mount point stays empty; neither marker is outside the volume |
| Unlock and reopen | The later writes are intact |
| Restore with a wrong or absent key, a symlinked archive or a symlinked recovery directory | Refused; nothing on the volume changes and nothing is written through the link |
| Restore with the correct key | Live store and archive are unchanged |
| Activate by renaming, then start without a rebuild | Refused |
| Rebuild through a symlink, with a non-private directory, a hard-linked log or an extra file, or on the replaced store | Refused |
| Rebuild at the final path | The restored files are unchanged; only `base.emda-cp` and `checkpoint.selection` are added, privately and on the mapper device; a second rebuild is refused |
| Reopen | Exactly the backed-up KV, documents and rows |
| Write, lock, unlock and reopen | Restored and new content persist; the raw image still lacks the markers |

The rebuild runs after the rename because the selection records an absolute
path.

LUKS2, archive and store keys are generated beside the image, outside the volume.

## Cleanup

The script unmounts the volume and anything over its recovery directory, closes the mapper, detaches the loop device and only then
deletes its scratch directory. If a release step fails, it exits non-zero,
keeps the directory and prints the mapper and loop names. Resolve the cause,
then release them in the same order using those names. The first command applies
only if the run stopped while the recovery directory was covered:

```sh
sudo umount /tmp/emda-luks2.SUFFIX/projects/app/recovery
sudo umount /tmp/emda-luks2.SUFFIX/projects/app
sudo cryptsetup close emda-luks2-SUFFIX
sudo losetup -d /dev/loopN
rm -rf --one-file-system /tmp/emda-luks2.SUFFIX
```

`SIGKILL` or a host failure skips cleanup, so the same resources can remain.

## Offline tests

These need no privileges and run with the other script tests:

```sh
python3 -m unittest discover -s scripts/tests -p test_luks2_drill.py
```

They check syntax, generated maintenance jobs, cleanup ordering and failure
handling, and the refusal, unchanged-data, plaintext, placement and
key-location assertions. To also run the tests that need a real server, build
it, set `EMDA_SERVER` and use a Python with TLS 1.3:

```sh
cargo build --features server --bin emda-server
EMDA_SERVER=target/debug/emda-server python3 -m unittest discover -s scripts/tests -p test_luks2_drill.py
```

The ordinary test runs the data client against a plain local project. The
native and economy tests run the script's whole sequences on a plain directory.
All use the generic `encrypted-backup` and `encrypted-restore` commands. The
sequence tests emulate locking, the device check and the volume, symlink and
mount refusals of `project-maintenance`; wrong-key, startup, wake and rebuild
refusals and the interrupted restore come from the real server. Two native
controls must fail: a wrong key that is accepted and a restore that is not
interrupted. No offline test exercises LUKS2, volume enforcement or
`project-maintenance`.

## Limits

- Native `store_key_file` encryption covers ordinary stores only. Economy
  projects reject it.
- The interrupted restore is a process kill during the staged log write, in the
  native pass only. Power loss and a kill during publication are not covered.
  Abandoned stages are set aside, not cleaned up.
- The cold wake checks unmount the volume but keep the mapper open, so the
  device number stays the same. Waking after the mapper was closed and reopened
  under a running server is not covered.
- The economy pass uses a few records and default economy options. Folds,
  reclaim, idle sleep, inline values and the 64 MiB memory limit are not
  covered.
- `rebuild-economy-data` checks the mapper UUID and file devices only with
  `--luks2-volume-uuid UUID`. Keep the mount and directory stable throughout
  the offline operation. This check does not enforce the project quota.
- `project-maintenance` is run directly, not through
  `emda-maintenance@.service` and its credentials, mounts or memory limit.
- Archives stay on the project volume. Off-host copies, and recovery after
  losing the volume or a key, are not exercised.
- Keys are held in the host's `/tmp` for the run. This does not demonstrate
  production key storage or rotation.
- Activation is the drill's own rename of stopped stores. The server has no
  activation command.
- Symlinked archives are covered in the economy pass only, and a recovery
  directory on another mount in the native pass only. Store directories or
  archives on another mount, a different mapper mounted in place and low disk
  are not covered.
- The plaintext scan looks for two known markers. It does not inspect swap,
  memory, core dumps or locations outside the scratch directory.
- TLS uses an ephemeral RSA certificate with hybrid key exchange optional by default;
  TLS is qualified separately.
