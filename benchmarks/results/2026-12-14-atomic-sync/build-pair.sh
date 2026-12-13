set -eu
mkdir -p old/sdk/python
cp sdk/python/emda_db.py old/sdk/python/
sh build.sh
cp target/release/emda-server baseline
cp candidate.rs src/remote/wire_hex.rs
cp candidate.py sdk/python/emda_db.py
sh build.sh
sha256sum baseline target/release/emda-server old/sdk/python/emda_db.py sdk/python/emda_db.py
