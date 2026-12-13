set -eu
sha256sum -c source.sha256
while read -r checksum path; do touch "$path"; done <source.sha256
sh build.sh >candidate.log 2>&1
sha256sum baseline target/release/emda-server sdk/python/emda_db.py >SHA256SUMS
if cmp -s baseline target/release/emda-server;then echo "identical binaries";exit 1;fi
cat SHA256SUMS
sh run.sh >result.json 2>progress
sh pressure.sh >low.json 2>pressure.log
gzip -n result.json low.json
sha256sum result.json.gz low.json.gz >archive.sha256
