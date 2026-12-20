set -eu
echo '4ab839db6067dfb21e04374cd3d2c44431965938f66fc8d5d70202b3ac63fc43  candidate.tar.gz' | sha256sum -c -
mkdir package work
tar xzf candidate.tar.gz -C package --strip-components=1
echo 'd883f5718098e72d708974220149f821e1f390d7eeba79a2e814709b419701d9  package/bin/emda-server' | sha256sum -c -
export TMPDIR="$PWD/work"
lab=scripts/benchmarks/kv_competitors/soak.py
sha256sum "$lab"
python3 -B instrument.py
sha256sum "$lab"
date -u
python3 -B watch.py &
probe=$!
trap 'touch finished' EXIT
run_load() {
  python3 -B "$lab" package/bin/emda-server "$@" --cycles 24 --interval 10 --atomic-probe
}
run_load ordinary --memory-mib 512 >ordinary.json 2>ordinary.err &
a=$!
run_load economy --memory-mib 64 --admission-wait-ms 250 --reclaim-wait-ms 250 >economy.json 2>economy.err &
b=$!
rc=0
wait "$a" || rc=1
wait "$b" || rc=1
touch finished
wait "$probe"
date -u
test "$rc" = 0
sha256sum *.json >SHA256SUMS
