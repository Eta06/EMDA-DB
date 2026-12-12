# 0.9.0-alpha.1 compatibility trials

Candidate commit `9905718fead2e1c70c6ba00819c417c216119284`.
These trials do not establish production readiness.

## macOS arm64

On macOS 27 with Rust 1.100.0, Python 3.15.2, OpenSSL 4.1.0 and
Node 24.19.0, build each worker with `cargo build --locked --features
server,packed-sql --bin emda-server` using a separate source archive.
The candidate used a local development build. See the binary SHA-256
values in the [0.7 log](wire07-alpha.log) and [0.8 log](wire08-alpha.log).

Use the [extended comparison script](../../../scripts/sdk_upgrade_matrix.py)
from this checkout. The 0.8 option was added after the candidate commit.
The Python and Node SDK implementations were byte-identical between
0.8.0 and the candidate. This tests the upgrade path with unchanged clients.

```sh
python3.15 scripts/sdk_upgrade_matrix.py "$server07" "$alpha"
python3.15 scripts/sdk_upgrade_matrix.py "$server08" "$alpha" --released-version 0.8.0
python3.15 scripts/upgrade_drill.py --base-ref v0.8.0 --candidate-ref 9905718fead2e1c70c6ba00819c417c216119284
```

For each older version all 24 combinations passed. Two workers, three
paths (direct, released ingress, candidate ingress), two project profiles
and two SDK revisions each exercise both Python and Node. In 0.7 paths
conditional mutations from the new client must be refused without
changing data. In the 0.8 comparison both clients must succeed even
through the older ingress. A deliberately mismatched 0.8 worker with
the 0.7 default was rejected before the test. An early invocation lost
its temporary Node executable before the first case. Both full runs used
a wrapper invoking `uv run --offline --no-project --with nodejs-wheel node`.

All six storage phases passed for each version, including older readers
on copies before and after reclaim and restoration of the original.
The separate upgrade drill completed 44 commands from Git archives and
removed its temporary directory. The harness used local sockets and
synthetic data. See the [drill scope](../../../docs/UPGRADE_DRILL.md).

## Linux release assets

The [release workflow](https://github.com/Eta06/EMDA-DB/actions/runs/49017561744)
published [0.9.0-alpha.1](https://github.com/Eta06/EMDA-DB/releases/tag/v0.9.0-alpha.1)
as a prerelease. The annotated tag object was
`1d94c266cc78101a7b41ba86d3fb08942d22269b`. The stable endpoint still
returned 0.8.0. Both downloaded [asset digests](github.json) matched
and the tagged package verifier passed.

Using GitHub CLI 2.103.3 on the Mac, we ran the [provenance checks](../../../docs/LINUX_RELEASE.md#verify-and-install)
separately for the archive and SHA256SUMS. Both passed. Substituting
`refs/tags/v0.8.0` alone or substituting `ci.yml` alone failed for each
file. The latter diagnostic only identified the issuer. The positive
[certificate and subject extracts](attestation-checks.json) record the
release workflow and the GitHub-hosted runner. These extracts are
summaries. Verify the downloaded assets yourself before unpacking.

The [inner checksums and version](install.txt) passed on Atlas x86_64.
Tests used the shipped binary, SHA-256
`b06923688cb8075269f9b05a2efa0e136f21ebbb511e409cbac0d44a04b5ec92`.
The isolated Docker tests used the [same Python image](../2026-12-12-08-shipped/endurance)
with no external network, ext4 temporary storage, two CPUs and 256 MiB
without swap for the combined test and worker processes.

- [Old readers and rollback](storage.txt) passed with the published
  0.8.0 binary and its Python SDK via `sdk_upgrade_matrix.py --storage-only`.
- [Crash upgrade](upgrade.json) killed 0.8.0 after a TLS send with the
  response unread. Both profiles retained the previous value on recovery
  and restart. The original generations and Linux xattrs remained unchanged.
- [Ten SDK tests](sdk.txt) passed, covering conditional KV, the SQL oracle
  and the two-profile idle, wake, reclaim and restart case.
- [Eight local tenants](harbor.json) passed `harbor_transfer_drill.py`
  with `--tenants 8 --overload --stalled-replies`. This exercises a local
  provider. It cannot demonstrate fencing on separate hosts.
- Both profiles restored [Mac archives](mac-create.json) on [Linux](linux-verify.json)
  and [Linux archives](linux-create.json) on [Mac](mac-verify.json) using
  `cross_host_restore.py` with `--new-witness v2` on Mac. Archive hashes
  matched across machines. Each destination rejected four negative cases.

### Surviving client

The [observer](../../../docs/DURABILITY_OBSERVER.md) ran on a separate Mac,
with the unpacked worker directly on Atlas. In [six process kills](observer.jsonl)
the recovered model matched 144 acknowledged ordinary operations and
143 economy operations. Five unanswered writes left the previous state.
One economy write took effect despite a lost reply. Never assume a lost
reply means the server rejected a write. These are process kills with
a live kernel and device. They do not qualify physical power loss.
