# Published 0.8.0 Linux upgrade rehearsal

The [release job](https://github.com/Eta06/EMDA-DB/actions/runs/49010979744)
published the [two assets](github.json) at 18:56 UTC. The annotated tag
resolves to `09d5af8ed21d9321fe5eb7a0a1f674ba11cda18b`. Both downloaded
SHA-256 digests matched GitHub. The repository verifier from that tag
checked the archive structure, the packaged files, the executable hash
and build metadata. The two [checksum lists and version check](install.txt)
passed on Linux. These assets do not have signed provenance.

## Reproduce

Use the tagged tree and a fresh, private directory for downloads.

```bash
set -eu
tag=v0.8.0
out=$(mktemp -d)
gh release download "$tag" --dir "$out"
python3 scripts/package_linux_release.py verify --tag "$tag" \
  --commit "$(git rev-parse "$tag^{commit}")" \
  --source-date-epoch "$(git log -1 --format=%ct "$tag")" --directory "$out"
(cd "$out" && sha256sum -c SHA256SUMS && tar -xzf emda-db-*.tar.gz)
(cd "$out"/emda-db-*/ && sha256sum -c SHA256SUMS && bin/emda-server --version)
```

The shipped executable hashes to
`2744a18d65e1249b1cacb2fb77763ab270044b88da759f35ba9144579e87472d`.
The [separate lab build](../2026-12-12-08-qualification) has a different
hash. The shipped executable could not run under glibc 2.36. The loader
reported a missing GLIBC_2.38 symbol version. It ran with glibc 2.41.
This pair of observations does not establish a minimum supported glibc.

## Linux results

Use disposable directories with Linux xattrs. Mount the tagged scripts,
deploy/harbor and sdk/python under /repo. Run from /repo with two CPUs,
256 MiB without swap, an ext4 scratch directory at /tmp and only loopback
in `python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d`.
Set EMDA_SERVER and OLD to the unpacked 0.8.0 and 0.7.0 executables,
and OLD_SDK to sdk/python/emda_db.py extracted from v0.7.0.

```bash
export EMDA_SERVER
(cd sdk/python && python -B -m unittest -v test_conditional_kv test_sql_oracle \
  test_emda_db.ClientTest.test_ordinary_and_economy_documents_idle_wake_reclaim_and_restart)
python -B scripts/crash_upgrade_drill.py "$OLD" "$EMDA_SERVER"
python -B scripts/sdk_upgrade_matrix.py "$OLD" "$EMDA_SERVER" --storage-only "$OLD_SDK"
python -B scripts/harbor_transfer_drill.py "$EMDA_SERVER" --tenants 8 --overload --stalled-replies
```

- All [ten TLS tests](sdk.txt) passed. They cover conditional writes,
  scopes, SQLite parity, mixed data, idle wake, reclaim and restart.
- [Process loss during upgrade](upgrade.json) preserved acknowledged
  writes on both profiles. The final unanswered request retained its
  previous value on both. Original files and Linux xattrs were preserved.
- The previous reader opened [stopped copies](storage.txt) after upgrade
  and after reclaim. Rollback used the original copy.
- [Eight tenants](harbor.json) passed the local Harbor ownership,
  overload, interrupted transfer and stalled reply checks. Peak memory
  was 50,270,208 bytes for the whole lab container with no OOM events.
  This does not qualify a remote volume provider.

## Independent machines

The [two-host drill](../../../docs/DURABILITY_OBSERVER.md#two-host-process-loss-drill)
from `917c85d3` ran the shipped worker directly on Linux with no container
limit. The macOS client retained the journal. [Six interruptions](observer.jsonl)
checked 285 acknowledged changes in total, plus one uncertain operation
per run. The unconfirmed operation had applied once and retained its
prior state five times. Every trial verified all 256 planned keys and the
live listing. The host remained powered throughout.

Using [cross_host_restore.py](../../../scripts/cross_host_restore.py)
from v0.8.0, transfer the synthetic archives and disposable key separately.
Run create on one machine and verify on the other. Add
`--new-witness v2` when verifying on macOS. The macOS participant was
a local arm64 debug build identified by hash in the reports.
[Mac creation](mac-create.json) and [Linux restore](linux-verify.json)
matched, as did [Linux creation](linux-create.json) and
[Mac restore](mac-verify.json). Each direction verified both profiles,
rejected four corrupted or unauthorized inputs before publication and
checked post-restore writes after restart. The original archive hashes
matched across hosts. No keys or archives accompany this report.

The initial observer counted an unknown outcome without distinguishing
a server error from transport loss. Use the stricter
[second run](observer-strict.jsonl) for process-loss qualification.
It required the recorder to be alive before requesting interruption, a
transport error, a complete terminal record and identical journal hashes
before and after verification. Each of six new projects recovered exactly
the state of its acknowledged operations (287 mutations across the six
projects). All six uncertain operations retained their prior values.
The request might not have reached the worker. Neither series establishes
which filesystem operation was executing at process exit.
