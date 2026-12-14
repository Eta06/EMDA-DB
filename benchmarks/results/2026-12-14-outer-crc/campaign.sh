set -eu
sh build.sh >build.log 2>&1 || { tail -12 build.log;exit 1; }
cp replay.py saved-forward-replay.py
bash driver.sh "$PWD"
sha256sum -c SHA256SUMS inputs.sha256
sh reverse.sh
sha256sum -c SHA256SUMS inputs.sha256
mkdir reverse
mv SHA256SUMS inputs.sha256 pressure.txt rows.jsonl.gz reverse/
cp saved-forward-replay.py replay.py
python3 -B review.py
