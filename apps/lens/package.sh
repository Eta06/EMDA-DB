#!/bin/sh
# Build a relocatable dist/Lens.app from a clean release build, for this Mac's architecture.
# The app needs an installed Python 3.15; it does not need this checkout.
set -eu
cd "$(dirname "$0")"

scratch=.build/package
app=dist/Lens.app
rm -rf "$scratch" "$app"

swift build -c release --product Lens --scratch-path "$scratch"
binary="$(swift build -c release --scratch-path "$scratch" --show-bin-path)/Lens"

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
echo "Built $(pwd)/$app"
