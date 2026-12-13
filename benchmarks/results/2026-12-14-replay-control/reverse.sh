set -eu
mkdir forward
mv rows.jsonl.gz inputs.sha256 pressure.txt SHA256SUMS forward/
rmdir scratch
sed -i 's/("AB" if pair % 4 in (0, 3) else "BA")/("BA" if pair % 4 in (0, 3) else "AB")/' replay.py
grep -q 'for arm in ("BA" if pair' replay.py
bash driver.sh "$PWD"
