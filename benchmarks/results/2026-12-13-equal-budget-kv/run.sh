set -eu
export TMPDIR="$PWD/scratch"
mkdir -p scratch drivers results
docker run --rm --cpus=2 -v "$PWD:/work" -w /work -e CARGO_INCREMENTAL=0 rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94 cargo build --locked --release -j2 --bin emda-server --features server,packed-sql
sha256sum target/release/emda-server
docker run --rm --cpus=1 -v "$PWD/drivers:/drivers" python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d python -m pip install --disable-pip-version-check --no-cache-dir --target /drivers 'psycopg[binary]==3.3.7' redis==6.4.0 pymongo==4.15.5 dnspython==2.9.2
for n in 1 4; do
  engines='sqlite ordinary redis economy postgres mongodb'
  if [ "$n" = 4 ]; then engines='mongodb postgres economy redis ordinary sqlite'; fi
  out="results/c$n"
  mkdir -p "$out"
  for e in $engines; do
    echo "start $n $e"; date -u
    python3 scripts/benchmarks/kv_competitors/docker_lab.py "$e" --binary target/release/emda-server --drivers "$PWD/drivers" --clients "$n" --preload 256 --ops 1000 --rounds 3 --equal-total > "$out/$e.json"
  done
  python3 -m scripts.benchmarks.kv_competitors.report "$out" --include-driver > "$out/table.md"
done
date -u
