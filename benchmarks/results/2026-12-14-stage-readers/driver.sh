set -eu
cd "$1"
sha256sum target/release/emda-server sdk/python/emda_db.py src/checkpoint_store/delta_store.rs src/checkpoint_store/delta_blocks.rs scripts/upgrade_drill.py replay.py run.sh build.sh >inputs.sha256
uptime >pressure.txt
cat /proc/pressure/{cpu,io,memory} >>pressure.txt
sh run.sh >rows.jsonl 2>trial.log || { tail -16 trial.log;exit 1; }
wc -l rows.jsonl
uptime >>pressure.txt
cat /proc/pressure/{cpu,io,memory} >>pressure.txt
gzip -n rows.jsonl
sha256sum inputs.sha256 pressure.txt rows.jsonl.gz >SHA256SUMS
