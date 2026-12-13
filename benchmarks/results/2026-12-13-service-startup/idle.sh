set -eu
export TMPDIR="$PWD/scratch"
mkdir -p idle
for e in ordinary economy redis postgres mongodb sqlite; do
  echo "$e"; date -u
  python3 -B scripts/benchmarks/kv_competitors/idle79.py "$e" --drivers "$PWD/drivers" --binary "$PWD/measured-server" --ops 200 --preload 50 --rounds 1 --clients 1 --equal-total --resource-samples 3 --idle-seconds 5 > "idle/$e.json"
done
python3 -B -m scripts.benchmarks.kv_competitors.report idle --include-driver > idle/report.md
