# LUKS2 project volume drill

[`luks2_project_volume.sh`](../scripts/tests/luks2_project_volume.sh) exercises
active stores, encrypted backup and restore on a throwaway LUKS2 volume. It
creates a 48 MiB image, loop device, mapper and ext4 mount under
`/tmp/emda-luks2.*`.

No result from the backup and restore steps has been recorded yet. Until a
Linux run is preserved, this is a harness and not qualification evidence for
[`acceptance:cryptography`](CRYPTO_QUALIFICATION.md).

## Run

Use an authorized, disposable Linux host. It needs passwordless `sudo`,
dm-crypt, loop devices, cryptsetup, ext4 tools, util-linux, GNU coreutils,
OpenSSL and Python 3 with TLS 1.3.

```sh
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
handling, and the refusal, plaintext, placement and key-location assertions.
To also run the drill's data client against a real server, set `EMDA_SERVER`
and use a Python with TLS 1.3:

```sh
EMDA_SERVER=target/debug/emda-server python3 -m unittest discover -s scripts/tests -p test_luks2_drill.py
```

That test uses a plain local project and the generic `encrypted-backup` and
`encrypted-restore` commands. It does not exercise LUKS2, volume enforcement or
`project-maintenance`.

## Limits

- Ordinary `data` and `sql` stores only. Economy recovery, native
  `store_key_file` encryption and managed checkpoints are not covered.
- `project-maintenance` is run directly, not through
  `emda-maintenance@.service` and its credentials, mounts or memory limit.
- Archives stay on the project volume. Off-host copies, and recovery after
  losing the volume or a key, are not exercised.
- Keys are held in the host's `/tmp` for the run. This does not demonstrate
  production key storage or rotation.
- Activation is the drill's own rename of stopped stores. The server has no
  activation command.
- Symlinked or off-volume archive and recovery paths, a different mapper
  mounted in place, cold wake, low disk, interrupted restore and power loss are
  not covered.
- The plaintext scan looks for two known markers. It does not inspect swap,
  memory, core dumps or locations outside the scratch directory.
- TLS uses an ephemeral RSA certificate with hybrid key exchange not required;
  TLS is qualified separately.
