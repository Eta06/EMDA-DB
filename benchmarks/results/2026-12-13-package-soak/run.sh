set -eu
echo '085563512ed081267dd831cedcd29e5ca77183d730a9d8709d718f9be1257448  candidate.tar.gz' | sha256sum -c -
mkdir package
tar xzf candidate.tar.gz -C package
(cd package/emda-db-0.9.0-x86_64-unknown-linux-gnu; sha256sum -c SHA256SUMS; echo 'f336bf6593a4bda507bb3be878e157b8609203c5a16f49d50fb1a8d61b1b5c9a  bin/emda-server' | sha256sum -c -)
mkdir -m700 scratch
export TMPDIR="$PWD/scratch"
server="$PWD/package/emda-db-0.9.0-x86_64-unknown-linux-gnu/bin/emda-server"
lab=scripts/benchmarks/kv_competitors/soak.py
date -u
sha256sum "$server"
python3 -B "$lab" "$server" ordinary --emda-runtime debian --memory-mib 512 --cycles 120 --interval 30 >ordinary.json 2>ordinary.err &
a=$!
python3 -B "$lab" "$server" economy --emda-runtime debian --memory-mib 64 --cycles 120 --interval 30 --reclaim-wait-ms 250 --admission-wait-ms 250 >economy.json 2>economy.err &
b=$!
rc=0
wait "$a" || rc=1
wait "$b" || rc=1
date -u
sha256sum ordinary.json economy.json
test "$rc" = 0
python3 -B scripts/benchmarks/kv_competitors/verify_soak.py ordinary.json economy.json --binary-sha256 "$(sha256sum "$server" | cut -d' ' -f1)" >verified.json
sha256sum ordinary.json economy.json verified.json > SHA256SUMS
