set -eu
for mode in sequential shuffled; do
    sed -e 's/(4096,)/(64,)/' -e 's/index == 1017/index == 1024/g' \
        -e 's/index == 1016/index == 1023/g' -e 's/\[1016\]/[1023]/g' -e 's/range(8):/range(4):/' compare.py >small.py
    if [ "$mode" = shuffled ]; then
        sed -i '/^            for i in range(4):/i\            import random; random.Random(42).shuffle(rows)' small.py
    fi
    sed -e 's/mkdir scratch/mkdir -p scratch/' -e 's/compare.py/small.py/' run.sh >small-run.sh
    sh small-run.sh >"$mode.json"
    gzip -n "$mode.json"
done
sha256sum sequential.json.gz shuffled.json.gz >small.sha256
