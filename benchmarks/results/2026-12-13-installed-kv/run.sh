set -eu
export TMPDIR="$PWD/scratch"
mkdir scratch drivers results package
echo '731a279791b5058a9863d3dea7b8a37030f37992253993a92addbbf4a6bb5fb2  candidate.tar.gz' | sha256sum -c -
tar xzf candidate.tar.gz --strip-components=1 -C package
(cd package; sha256sum -c SHA256SUMS)
sha256sum package/bin/emda-server
docker run --rm --cpus=1 -v "$PWD/drivers:/drivers" python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d python -m pip install --disable-pip-version-check --no-cache-dir --target /drivers 'psycopg[binary]==3.3.7' redis==6.4.0 pymongo==4.15.5 dnspython==2.9.2
for cell in c4 c1 large4 large1; do
  n=${cell#c}; bytes=64
  case "$cell" in large*) n=${cell#large}; bytes=4096;; esac
  engines='sqlite ordinary redis economy postgres mongodb'
  if [ "$n" = 1 ]; then engines='mongodb postgres economy redis ordinary sqlite'; fi
  out="results/$cell"
  mkdir "$out"
  for e in $engines; do
    echo "start $n $e"; date -u
    extra=''
    if [ "$cell" = c1 ]; then extra='--resource-samples 3 --idle-seconds 5'; fi
    python3 scripts/benchmarks/kv_competitors/docker_lab.py "$e" --binary package/bin/emda-server --drivers "$PWD/drivers" --clients "$n" --value-bytes "$bytes" --preload 256 --ops 1000 --rounds 3 --equal-total $extra > "$out/$e.json"
  done
  python3 -m scripts.benchmarks.kv_competitors.report "$out" --include-driver > "$out/table.md"
done
date -u
(cd results; sha256sum */* > SHA256SUMS)
