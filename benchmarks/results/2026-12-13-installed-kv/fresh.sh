set -eu
export TMPDIR="$PWD/scratch"
mkdir fresh-results
cd fresh
for engine in sqlite ordinary redis economy postgres mongodb; do
  date -u
  echo "$engine"
  python3 -B scripts/benchmarks/kv_competitors/docker_lab.py "$engine" \
    --binary ../package/bin/emda-server --drivers "$PWD/../drivers" --clients 1 \
    --value-bytes 64 --preload 256 --ops 1000 --rounds 3 --equal-total \
    --resource-samples 3 --idle-seconds 5 > "../fresh-results/$engine.json"
done
python3 -B -m scripts.benchmarks.kv_competitors.report ../fresh-results --include-driver > ../fresh-results/table.md
cd ../fresh-results
sha256sum *.json table.md > SHA256SUMS
date -u
