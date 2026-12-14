set -eu
sha256sum target/release/emda-server sdk/python/emda_db.py scripts/upgrade_drill.py src/checkpoint_store/delta_store.rs compare.py run.sh build.sh >inputs.sha256
uptime >pressure.txt
cat /proc/pressure/* >>pressure.txt
sh run.sh >rows.json 2>trial.log || { tail -20 trial.log; exit 1; }
uptime >>pressure.txt
cat /proc/pressure/* >>pressure.txt
gzip -n rows.json
sha256sum rows.json.gz pressure.txt inputs.sha256 >SHA256SUMS
