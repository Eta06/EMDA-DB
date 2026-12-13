set -eu
export PATH=/lab/tools:$PATH PYTHONDONTWRITEBYTECODE=1
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
name=emda-db-0.9.0-x86_64-unknown-linux-gnu
tar xzf linux-release/$name.tar.gz -C "$scratch"
export EMDA_SERVER="$scratch/$name/bin/emda-server"
cmp target/release/emda-server "$EMDA_SERVER"
sha256sum "$EMDA_SERVER"
python -m scripts.tests.test_sql_scope_load
(cd sdk/node; node --test test.mjs test_kv_keys.mjs test_partition_reads.mjs)
(cd sdk/python; python -m unittest discover)
python -B scripts/benchmarks/tls_identity_pilot.py --openssl /usr/bin/openssl --management --harbor --require-ml-dsa --node /lab/tools/node --rust-client "$PWD/target/release/examples/tls_identity_client" --worker-crl
python -B scripts/harbor_transfer_drill.py "$EMDA_SERVER" --tenants 8
echo PASS-extra
