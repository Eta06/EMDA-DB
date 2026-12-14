# Management client revocation across two issuers

The live management test uses a root, intermediate and ML-DSA-65 client.
It checks a successful authenticated request, revocation at either depth,
expired, unrelated and damaged lists, and retention of the prior refusal
after a failed reload. The test uses new connections. A listener that
starts successfully can still reject clients at handshake time.

[macOS arm64](mac.log) used a debug server. The first two compiler lines
were removed and the binary path shortened. The server unit suite
(79 tests) and the targeted management service test also passed locally.

[Linux x86-64](linux.log) uses a release build from the same
[changed sources and tests](inputs.sha256). The additional rotation probes
exercise management mTLS and direct and Harbor routes with disposable
credentials. These development builds provide no signed candidate evidence.
The probes do not simulate concurrent publishers or a crash between renames.

## Reproduction

From the repository root at the revision adding this directory, with
the pinned Docker images cached and network access for build inputs,
run the following in Bash on Linux.

```sh
set -eo pipefail
work=$(mktemp -d)
base=benchmarks/results/2026-12-14
git archive HEAD Cargo.lock Cargo.toml src examples tests/fixtures scripts sdk deploy/harbor | tar xf - -C "$work"
cp "$base-linux-sdk-tls"/{node,build}.sh "$base-management-chain-crl"/{run.sh,inputs.sha256} "$work/"
cd "$work"
sh node.sh
sh build.sh
sh run.sh
```

On macOS, from the checkout with Python 3.15 and OpenSSL 4.1, run

```sh
cargo build --locked --features server,packed-sql --bin emda-server
EMDA_SERVER="${CARGO_TARGET_DIR:-target}/debug/emda-server" python3.15 -B -W error -m scripts.check_packaged_tls
cargo test --locked --features server,packed-sql --bin emda-server
cargo test --locked --features server,packed-sql --test service remote_key_gateway_requires_client_certificate_and_management_grant -- --exact
```
