set -eu
export TMPDIR="$PWD/work"
for arm in ordinary default wait; do
  profile=economy
  set -- --memory-mib 64
  case "$arm" in
    ordinary) profile=ordinary; set -- --memory-mib 512 ;;
    wait) set -- "$@" --admission-wait-ms 250 --reclaim-wait-ms 250 ;;
  esac
  python3 -B scripts/benchmarks/kv_competitors/soak.py target/release/emda-server "$profile" \
    --emda-runtime python --cycles 6 --interval 5 --keys 8192 \
    --atomic-probe "$@" >"timing-$arm.json"
done
sha256sum timing-*.json >timing.sha256
