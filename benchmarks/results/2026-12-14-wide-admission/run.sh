set -eu
mkdir -m700 work
export TMPDIR="$PWD/work"
server=target/release/emda-server
sha256sum "$server"
for arm in 1-default 2-wait 3-wait 4-default 5-wait 6-default 7-default 8-wait; do
  echo "$arm $(date -u)"
  set --
  case "$arm" in
    *-wait) set -- --admission-wait-ms 250 --reclaim-wait-ms 250 ;;
  esac
  python3 -B scripts/benchmarks/kv_competitors/soak.py "$server" economy \
    --emda-runtime python --memory-mib 64 --cycles 6 --interval 5 --keys 8192 \
    --atomic-probe "$@" >"$arm.json"
done
date -u
sha256sum [1-8]-*.json >SHA256SUMS
