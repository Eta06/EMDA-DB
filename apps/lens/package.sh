#!/bin/sh
# Build a relocatable dist/Lens.app from a clean release build, for this Mac's architecture.
# Pass --universal to build arm64+x86_64 instead. The app needs an installed
# Python 3.15; it does not need this checkout.
set -eu
cd "$(dirname "$0")"

universal=false
while [ "$#" -ne 0 ]; do
    case "$1" in
        --universal) universal=true ;;
        *)
            echo "usage: package.sh [--universal]" >&2
            exit 2
            ;;
    esac
    shift
done

scratch_root=${LENS_SCRATCH:-.build/package}
mkdir -p -- "$scratch_root"
scratch=$(mktemp -d "$scratch_root/build.XXXXXXXX")
trap 'rm -rf -- "$scratch"' EXIT
dist=${LENS_DIST:-dist}
app=$dist/Lens.app
if [ -n "${LENS_DIST:-}" ]; then
    mkdir -p -- "$dist"
    mkdir -- "$app" || exit 1
else
    rm -rf -- "$app"
fi

if "$universal"; then
    arm64=arm64-apple-macosx14.0
    x86_64=x86_64-apple-macosx14.0
    for triple in "$arm64" "$x86_64"; do
        swift build -c release --product Lens --scratch-path "$scratch/$triple" --triple "$triple"
    done
    lipo -create -output "$scratch/Lens" \
        "$(swift build -c release --scratch-path "$scratch/$arm64" --triple "$arm64" --show-bin-path)/Lens" \
        "$(swift build -c release --scratch-path "$scratch/$x86_64" --triple "$x86_64" --show-bin-path)/Lens"
    binary=$scratch/Lens
else
    swift build -c release --product Lens --scratch-path "$scratch"
    binary="$(swift build -c release --scratch-path "$scratch" --show-bin-path)/Lens"
fi

mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources/python"
cp "$binary" "$app/Contents/MacOS/Lens"
# Debug symbols name the build directory.
strip -S "$app/Contents/MacOS/Lens"
cp Info.plist "$app/Contents/Info.plist"
cp bridge.py "$app/Contents/Resources/bridge.py"
cp ../../sdk/python/emda_db.py "$app/Contents/Resources/python/emda_db.py"
cp ../../LICENSE ../../NOTICE "$app/Contents/Resources/"
# The Finder icon is the same artwork the running app puts in the Dock.
"$binary" --export-icon "$scratch/Lens.iconset"
iconutil -c icns "$scratch/Lens.iconset" -o "$app/Contents/Resources/Lens.icns"
plutil -lint -s "$app/Contents/Info.plist"

# Ad-hoc only, to seal the bundle for local use. This is not a Developer ID signature.
codesign --force --sign - "$app"

checkout="$(cd ../.. && pwd -P)"
if grep -rqF "$checkout" "$app"; then
    echo "package.sh: $app still refers to $checkout" >&2
    exit 1
fi
echo "Built $(cd "$app" && pwd -P)"
