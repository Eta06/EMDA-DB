# Upgrade and restore from v0.5.0

The [upgrade drill](../scripts/upgrade_drill.py) builds the released server
and a candidate from resolved Git commits in a temporary directory. It uses
separate targets and throwaway stores. It never opens your running projects.
Use a clone with the v0.5.0 tag, Git, Cargo, Rust, OpenSSL and a Python 3.15
installation supporting X25519MLKEM768 and TLS_AES_256_GCM_SHA384.

```sh
python3.15 -m unittest scripts/tests/test_upgrade_drill.py
python3.15 scripts/upgrade_drill.py --base-ref v0.5.0 --candidate-ref HEAD \
  --json-out /tmp/emda-upgrade-result.json
```

Use a new private output path for the report. It includes local paths,
commands and temporary port numbers. The drill removes its scratch directory
on exit unless you use `--keep-temp`. A retained directory includes test
credentials, key files, plaintext stores and private keys. Use only on a
trusted host. The drill ignores uncommitted changes.

## Operator procedure

Stop writes and close the worker. Keep the previous binary, configuration,
credentials, keys, original data directory and verified backup until the
candidate has passed application checks. Never start both versions on the
same directory. To roll back before admitting new writes, restart the previous
binary on the untouched original. Once the new server acknowledges writes,
reverting to an old backup alone would lose those changes.

For an ordinary project with data and SQL, use the project archive commands
in the [server guide](SELF_HOSTED_SERVER.md). Restore into a new destination.
Enable the matching store key when restoring to encrypted stores. Before
cutover, check documents, KV entries, SQL and a restart on the copy.

For an economy project, back up the data store alone. There is no SQL log
for the two-store project archive command. Run these commands as the worker
account with the service stopped. Protect the archive key separately. Set
`MAX_LOG_BYTES` to a positive decimal byte limit covering the source log.

```sh
umask 077
emda-server encrypted-backup "$OLD_PROJECT/data" "$ARCHIVE" "$ARCHIVE_KEY"
emda-server encrypted-verify "$ARCHIVE" "$ARCHIVE_KEY" "$MAX_LOG_BYTES"
mkdir -m 700 "$NEW_PROJECT"
emda-server encrypted-restore "$ARCHIVE" "$NEW_PROJECT/data" "$ARCHIVE_KEY"
emda-server rebuild-economy-data "$NEW_PROJECT/data"
```

Restore directly at the final path. The selection references its checkpoint
by path. The restored store is plaintext. Set the correct owner, directory
permissions, economy quota and project configuration before serving it.
The rebuild requires room for the new index and temporary spill files.
It refuses an existing selection and an unwitnessed tail. If interrupted,
keep the archive and retry the restore in a fresh destination. See the
[Harbor guide](../deploy/harbor/README.md) for limits.

## Recorded run

On macOS arm64, the drill upgraded `ec51c284` (v0.5.0) to `a4bea8cb`
(v0.6.1) using Python 3.15.2, OpenSSL 4.1.0 and Rust 1.100.0.
Use `--candidate-ref v0.6.1` to reproduce the tagged run. Both builds used
Git archives, excluding local edits.
All 44 recorded commands met their expected outcomes, including
deliberate refusals. The temporary directory was removed.

- Ordinary projects retained short, inline and heap keys, binary values,
  overwrites, deletions, typed documents and parameterized SQL. The candidate
  wrote additional data, restarted and backed up the upgraded project.
- The candidate verified the old encrypted archives and restored both a
  native encrypted project and independent plaintext stores. Attempting to
  overwrite an existing project failed.
- Economy KV survived direct upgrade and reclaim. The plain restored log
  could not open as a managed store until the rebuild. The rebuild preserved
  the log hash, a second rebuild refused overwrite, and the managed project
  retained the restored keys and a new write across restart. SQL and document
  requests were rejected under the original KV-only configuration.
- SHA-256 manifests of all original file contents and archives matched after
  restore. This check does not compare file metadata or extended attributes.

This exercise covers a clean shutdown, local files and the server feature.
It does not test power loss, cross-host replication, Linux metadata witnesses,
packed SQL, Harbor ingress or a 64 MiB limit during rebuild. The v0.5.0
economy fixture has no documents.

## 0.6.1 to 0.7.0 candidate

The same 44-command drill passed on a clean macOS arm64 checkout using
the v0.6.1 tag (a4bea8cb) and aad4bbdd. Reproduce it with

```sh
python3.15 scripts/upgrade_drill.py --base-ref v0.6.1 --candidate-ref aad4bbdd
```

The environment used Rust 1.100.0, Python 3.15.2 and OpenSSL 4.1.0. The
four intended refusals covered project backup without a SQL store, restoring
over an existing destination, using a plain log as managed data, and
rebuilding over an existing selection. Original data and archive hashes
were preserved. The temporary directory was removed. The fixture uses
the original KV-only economy settings, even on the newer releases. It
does not cover an economy store with document or SQL rows.
