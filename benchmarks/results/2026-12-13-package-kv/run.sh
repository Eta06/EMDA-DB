set -eu
export TMPDIR="$PWD/scratch"
mkdir scratch drivers results package
echo '085563512ed081267dd831cedcd29e5ca77183d730a9d8709d718f9be1257448  candidate.tar.gz' | sha256sum -c -
tar xzf candidate.tar.gz --strip-components=1 -C package
(cd package; sha256sum -c SHA256SUMS)
sha256sum package/bin/emda-server
docker run --rm --cpus=1 -v "$PWD/drivers:/drivers" python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d python -m pip install --disable-pip-version-check --no-cache-dir --target /drivers 'psycopg[binary]==3.3.7' redis==6.4.0 pymongo==4.15.5 dnspython==2.9.2
for n in 4 1; do
  engines='sqlite ordinary redis economy postgres mongodb'
  if [ "$n" = 1 ]; then engines='mongodb postgres economy redis ordinary sqlite'; fi
  out="results/c$n"
  mkdir "$out"
  for e in $engines; do
    echo "start $n $e"; date -u
    extra=''
    if [ "$n" = 1 ]; then extra='--resource-samples 3 --idle-seconds 5'; fi
    python3 scripts/benchmarks/kv_competitors/docker_lab.py "$e" --binary package/bin/emda-server --drivers "$PWD/drivers" --clients "$n" --preload 256 --ops 1000 --rounds 3 --equal-total $extra > "$out/$e.json"
  done
  python3 -m scripts.benchmarks.kv_competitors.report "$out" --include-driver > "$out/table.md"
done
date -u
(cd results; sha256sum c*/* > SHA256SUMS)
