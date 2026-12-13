set -eu
export TMPDIR="$PWD/scratch"
mkdir -m700 scratch reports
binary="$PWD/target/release/emda-server"
drive=scripts/benchmarks/kv_competitors/soak.py
trial() {
  name=$1
  profile=$2
  memory=$3
  shift 3
  python3 -B "$drive" "$binary" "$profile" --memory-mib "$memory" --emda-runtime python \
    --keys 2048 --cycles 8 --interval 2 "$@" > "reports/$name.json"
  sha256sum "reports/$name.json"
}
trial a1 economy 64 --reclaim-wait-ms 250
trial b1 economy 64 --reclaim-wait-ms 250 --admission-wait-ms 250
trial b2 economy 64 --reclaim-wait-ms 250 --admission-wait-ms 250
trial a2 economy 64 --reclaim-wait-ms 250
trial no_wait economy 64
trial ordinary ordinary 512
