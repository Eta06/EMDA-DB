set -eu
export TMPDIR="$PWD/scratch"
mkdir scratch drivers results package
echo 'c48b7d174f1ed2c1a93aa466bd257047f78fa7c77cf702df938919a85126bb1c  candidate.tar.gz' | sha256sum -c -
tar xzf candidate.tar.gz --strip-components=1 -C package
(cd package; sha256sum -c SHA256SUMS)
sha256sum package/bin/emda-server
docker run --rm --cpus=1 -v "$PWD/drivers:/drivers" python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d python -m pip install --disable-pip-version-check --no-cache-dir --target /drivers 'psycopg[binary]==3.3.7' redis==6.4.0 pymongo==4.15.5 dnspython==2.9.2
for cell in 4-64 1-4096 4-4096 1-64; do
clients=${cell%-*}
bytes=${cell#*-}
mkdir "results/$cell"
for order in \
  'ordinary economy mongodb redis postgres sqlite' \
  'economy redis ordinary sqlite mongodb postgres' \
  'redis sqlite economy postgres ordinary mongodb' \
  'sqlite postgres redis mongodb economy ordinary' \
  'postgres mongodb sqlite ordinary redis economy' \
  'mongodb ordinary postgres economy sqlite redis'
do
  set -- $order
  out="results/$cell/first-$1"
  mkdir "$out"
  for engine in "$@"; do
    echo "$out $engine $(date -u +%FT%TZ)" | tee -a "results/$cell/order.log"
    python3 scripts/benchmarks/kv_competitors/docker_lab.py "$engine" \
      --binary package/bin/emda-server --drivers "$PWD/drivers" \
      --clients "$clients" --value-bytes "$bytes" --preload 256 --ops 1000 --rounds 1 \
      --equal-total > "$out/$engine.json"
  done
  python3 -m scripts.benchmarks.kv_competitors.report "$out" --include-driver --operations > "$out/table.md"
done
(cd "results/$cell"; sha256sum */* order.log > SHA256SUMS)
done
