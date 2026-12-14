set -eu
mkdir results
set -- sqlite ordinary postgres economy redis
for round in 1 2 3 4 5; do
    for engine in "$@"; do
        widths='16 64'
        if [ "$((round % 2))" = 0 ]; then widths='64 16'; fi
        for width in $widths; do
            echo "$width $round $engine $(date -u +%FT%TZ)"
            python3 scripts/benchmarks/kv_competitors/docker_lab.py "$engine" \
                --binary "$PWD/target/release/emda-server" --drivers "$PWD/drivers" \
                --equal-total --atomic-width "$width" --preload 0 --ops 4096 --value-bytes 1024 \
                >"results/$width-$round-$engine.json"
        done
    done
    first=$1
    shift
    set -- "$@" "$first"
done
sha256sum results/*.json order.log >trial.sha256
tar czf trials.tar.gz results order.log trial.sha256
sha256sum trials.tar.gz >archive.sha256
