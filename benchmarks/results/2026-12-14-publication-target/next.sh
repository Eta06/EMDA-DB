set -eu
mkdir sixteen
mv rows.jsonl.gz inputs.sha256 pressure.txt SHA256SUMS sixteen/
cp replay.py sixteen/
rmdir scratch
sed -i 's/if arm == "A" else "16"/if arm == "A" else "8"/;s/("AB" if pair % 4 in (0, 3) else "BA")/("BA" if pair % 4 in (0, 3) else "AB")/' replay.py
grep 'EMDA_TARGET_MIB.*else "8"' replay.py
bash driver.sh "$PWD"
mkdir eight
mv rows.jsonl.gz inputs.sha256 pressure.txt SHA256SUMS eight/
cp replay.py eight/
