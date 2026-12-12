# Restoring a project on another host

The [drill](../../../scripts/cross_host_restore.py) created fresh synthetic
projects and moved encrypted archives between macOS arm64 and Linux x86-64.
The sender and receiver used independent TLS credentials. Each receiver
rejected a corrupted archive and an incorrect key for each profile before
publishing a destination. Archive sizes and SHA-256 digests match across hosts.

- [macOS source](darwin-create.json) to [Linux destination](linux-verify.json)
  passed with the ordinary restore commands on 0.7.0 (aad4bbdd).
- [Linux source](linux-create.json) on 0.7.0 to [macOS destination](darwin-verify.json)
  required the new 0.8 development build for economy. The default plaintext
  restore of the Linux V3 log on macOS correctly refused publication because
  the Linux metadata witness was unavailable. Explicitly selecting a fresh
  V2 witness succeeded. The ordinary pair used native encrypted restore.

The check verifies KV, documents and SQL after restore, additional writes,
grant-zero economy reclaim and a restart. This covers small frozen backups
only. It does not prove live migration, preservation of log identity or
compatibility of incremental segments with a new log.

Run with a private, new archive directory and a separate key path. Keep
the archive key outside the archive directory. Transfer both securely.

```sh
python3.15 scripts/cross_host_restore.py create /path/to/server /private/path/archives /private/key
python3.15 scripts/cross_host_restore.py verify /path/to/server /private/path/archives /private/key
# For a new economy log identity on a host without Linux xattrs
python3.15 scripts/cross_host_restore.py verify /path/to/server /private/path/archives /private/key --new-witness v2
```
