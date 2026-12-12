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
