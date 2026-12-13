set -eu
export TMPDIR="$PWD/scratch"
mkdir -p wake
for e in ordinary economy; do
  echo "$e"; date -u
  python3 -B scripts/benchmarks/kv_competitors/wake.py "$e" --drivers "$PWD/drivers" --binary "$PWD/measured-server" --ops 200 --preload 50 --rounds 1 --clients 1 --equal-total --resource-samples 3 --idle-seconds 5 > "wake/$e.json"
done
