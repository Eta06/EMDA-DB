set -eu
py=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
docker run --rm --pull=never --network none --cpus=2 --memory=512m --memory-swap=512m \
    -v "$PWD:/lab:ro" -w /lab -e EMDA_SERVER=/lab/candidate/bin/emda-server "$py" sh -ec '
    . /lab/install.sh
    sha256sum "$EMDA_SERVER"
    python -B -m scripts.tests.test_sql_scope_load
    (cd sdk/python; python -B -m unittest discover -v)
    (cd sdk/node; /lab/node --test test.mjs test_kv_keys.mjs test_kv_put_many.mjs test_partition_reads.mjs)
    python -B scripts/harbor_transfer_drill.py "$EMDA_SERVER" --tenants 8
    ' >sdks.log 2>&1 || { tail -20 sdks.log; exit 1; }
sha256sum sdks.log
