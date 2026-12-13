# LUKS2 project volume drill

[`luks2_project_volume.sh`](../scripts/tests/luks2_project_volume.sh) exercises
active stores, encrypted backup and restore on a throwaway LUKS2 volume, first
with the ordinary profile and then with the economy profile. It
creates a 48 MiB image, loop device, mapper and ext4 mount under
`/tmp/emda-luks2.*`.

## Linux evidence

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
| End of run | No LUKS2 or archive key bytes are on the volume |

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

LUKS2 and archive keys are generated beside the image, outside the volume.

## Cleanup

The script unmounts, closes the mapper, detaches the loop device and only then
deletes its scratch directory. If a release step fails, it exits non-zero,
keeps the directory and prints the mapper and loop names. Resolve the cause,
then release them in the same order using those names:

```sh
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
economy test runs the script's whole economy sequence on a plain directory.
Both use the generic `encrypted-backup` and `encrypted-restore` commands. The
economy test emulates locking, the device check and the volume and symlink
refusals of `project-maintenance`; wrong-key, startup and rebuild refusals come
from the real server. Neither test exercises LUKS2, volume enforcement or
`project-maintenance`.

## Limits

- Native `store_key_file` encryption is not covered. Economy projects reject
  it.
- The economy pass uses a few records and default economy options. Folds,
  reclaim, idle sleep, inline values and the 64 MiB memory limit are not
  covered.
- `rebuild-economy-data` takes only a directory. It does not check the LUKS2
  UUID or mount. The drill checks the device itself; operators must do the same.
- `project-maintenance` is run directly, not through
  `emda-maintenance@.service` and its credentials, mounts or memory limit.
- Archives stay on the project volume. Off-host copies, and recovery after
  losing the volume or a key, are not exercised.
- Keys are held in the host's `/tmp` for the run. This does not demonstrate
  production key storage or rotation.
- Activation is the drill's own rename of stopped stores. The server has no
  activation command.
- Symlinked archive and recovery paths are covered in the economy pass only.
  Paths on another mount, a different mapper mounted in place, cold wake, low
  disk, interrupted restore and power loss are not covered.
- The plaintext scan looks for two known markers. It does not inspect swap,
  memory, core dumps or locations outside the scratch directory.
- TLS uses an ephemeral RSA certificate with hybrid key exchange not required;
  TLS is qualified separately.
