# Restoring 0.8.0 archives with the 0.9.0 alpha

The [two records](archive.jsonl) cover the published Linux x86_64
executables, using the restore driver at `3fc0bdf1`. Both ran on Atlas
in a private loopback-only Python 3.15 container with two CPUs and
512 MiB of memory, swap disabled. The archive and verification phases
ran on the same host. For a separate cross-host trial see the
[alpha results](../2026-12-12-09-alpha).

With the verified packages unpacked, set `old` and `new` to the two
absolute executable paths for 0.8.0 and 0.9.0-alpha.1. Use an empty
private workspace. The operator must protect the archive key.

```bash
set -eu
work=$(mktemp -d)
python3.15 -B scripts/cross_host_restore.py create "$old" "$work/old" "$work/key"
python3.15 -B scripts/cross_host_restore.py verify "$new" "$work/old" "$work/key"
```

Both profiles reopened. Archive hashes matched after restore. The six
negative checks required the expected authentication diagnostic and
an absent destination. They covered damage to the project manifest,
either project member or the economy archive and incorrect keys for
each profile. This run qualifies that pair of binaries only.
