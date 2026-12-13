set -eu
mkdir -p results
for size in 64 4096;do
  n=0
  for order in 'sqlite ordinary postgres economy redis' 'ordinary postgres economy redis sqlite' 'postgres economy redis sqlite ordinary' 'economy redis sqlite ordinary postgres' 'redis sqlite ordinary postgres economy';do
    n=$((n+1))
    for engine in $order;do
      echo "$size $n $engine $(date -u +%FT%TZ)"
      python3 scripts/benchmarks/kv_competitors/docker_lab.py "$engine" --binary "$PWD/target/release/emda-server" --drivers "$PWD/drivers" --equal-total --atomic-width 16 --preload 0 --ops 2048 --value-bytes "$size" >"results/$size-$n-$engine.json"
    done
  done
done
