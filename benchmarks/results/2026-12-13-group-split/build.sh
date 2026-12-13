set -eu
for pair in 'base keys' 'buffer both'; do
    for arm in $pair; do
        (cd "$arm" && sh build.sh "$arm" >build.log 2>&1 && cp "$arm-small" "$arm-large" ..) &
    done
    wait
    for arm in $pair; do
        test -x "$arm-large" || { tail -20 "$arm/build.log"; exit 1; }
    done
done
sha256sum *-large *-small >binaries.sha256
