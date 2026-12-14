set -eu
echo '4ab839db6067dfb21e04374cd3d2c44431965938f66fc8d5d70202b3ac63fc43  candidate.tar.gz' | sha256sum -c -
mkdir package
tar xzf candidate.tar.gz -C package
(cd package/emda-db-0.9.0-x86_64-unknown-linux-gnu; sha256sum -c SHA256SUMS; echo 'd883f5718098e72d708974220149f821e1f390d7eeba79a2e814709b419701d9  bin/emda-server' | sha256sum -c -)
mkdir -m700 scratch
export TMPDIR="$PWD/scratch"
server="$PWD/package/emda-db-0.9.0-x86_64-unknown-linux-gnu/bin/emda-server"
lab=scripts/benchmarks/kv_competitors/soak.py
date -u
sha256sum "$server"
python3 -B "$lab" "$server" ordinary --emda-runtime debian --memory-mib 512 --cycles 120 --interval 30 --atomic-probe >ordinary.json 2>ordinary.err &
a=$!
python3 -B "$lab" "$server" economy --emda-runtime debian --memory-mib 64 --cycles 120 --interval 30 --atomic-probe --reclaim-wait-ms 250 --admission-wait-ms 250 >economy.json 2>economy.err &
b=$!
rc=0
wait "$a" || rc=1
wait "$b" || rc=1
date -u
sha256sum ordinary.json economy.json
test "$rc" = 0
python3 -B scripts/benchmarks/kv_competitors/verify_soak.py ordinary.json economy.json --require-atomic-probe --binary-sha256 "$(sha256sum "$server" | cut -d' ' -f1)" >verified.json
sha256sum ordinary.json economy.json verified.json > SHA256SUMS
