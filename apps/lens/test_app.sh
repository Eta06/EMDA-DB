#!/bin/sh
# Package Lens, move it out of the checkout and test it there.
# Pass --universal to package for both Apple silicon and Intel.
# Needs target/debug/emda-server (or EMDA_SERVER) for the bridge tests.
set -eu
distribution=false
universal=false
team=
source_app=
while [ "$#" -ne 0 ]; do
    case "$1" in
        --universal)
            universal=true
            shift
            ;;
        --distribution)
            if [ "$#" -lt 3 ] || [ "${3##*/}" != Lens.app ]; then
                echo "usage: test_app.sh [--universal] [--distribution TEAM_ID path/to/Lens.app]" >&2
                exit 2
            fi
            distribution=true
            team="$2"
            source_app="$(cd -- "$(dirname -- "$3")" && pwd -P)/Lens.app"
            shift 3
            ;;
        *)
            echo "usage: test_app.sh [--universal] [--distribution TEAM_ID path/to/Lens.app]" >&2
            exit 2
            ;;
    esac
done
cd "$(dirname "$0")"
lens="$(pwd -P)"
checkout="$(cd ../.. && pwd -P)"
python="${EMDA_LENS_PYTHON:-python3.15}"
profiles="$HOME/Library/Application Support/EMDA Lens"

if "$distribution"; then
    ./verify_distribution.sh "$team" "$source_app"
    output="$(dirname "$source_app")/Lens.zip"
    if [ -e "$output" ] || [ -L "$output" ]; then
        echo "Refusing to replace $output" >&2
        exit 1
    fi
else
    if "$universal"; then
        ./package.sh --universal
    else
        ./package.sh
    fi
    source_app=${LENS_DIST:-dist}/Lens.app
fi
work="$(cd "$(mktemp -d)" && pwd -P)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/home"
ditto -c -k --keepParent "$source_app" "$work/Lens.zip"
ditto -x -k "$work/Lens.zip" "$work/moved here"
app="$work/moved here/Lens.app"

if "$distribution"; then
    ./verify_distribution.sh "$team" "$app"
fi

# otool cannot see statically linked Swift packages. Inspect the resolved
# manifest and the two bundled scripts before checking dynamic linkage.
swift package dump-package > "$work/package.json"
"$python" -I -S - "$work/package.json" "$app/Contents/Resources" <<'PYTHON'
import ast
import json
from pathlib import Path
import sys

manifest, resources = map(Path, sys.argv[1:])
if json.loads(manifest.read_text())["dependencies"] != []:
    raise SystemExit("Review Swift package dependencies and update the bundled notices")
for path in (resources / "bridge.py", resources / "python/emda_db.py"):
    allowed = sys.stdlib_module_names
    if path.name == "bridge.py":
        allowed = allowed | {"emda_db"}
    for node in ast.walk(ast.parse(path.read_bytes())):
        if isinstance(node, ast.Import):
            names = [item.name for item in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = ["." * node.level + (node.module or "")]
        else:
            continue
        for name in names:
            if name.partition(".")[0] not in allowed:
                raise SystemExit(f"Review new Lens dependency in {path.name} at line {node.lineno}: {name}")
PYTHON

# Bundle metadata, legal/resource parity, no bytecode, system-only dynamic libraries, and seal.
codesign --verify --deep --strict "$app"
plist="$app/Contents/Info.plist"
cmp Info.plist "$plist"
test "$(plutil -extract CFBundleExecutable raw "$plist")" = Lens
test "$(plutil -extract CFBundleIdentifier raw "$plist")" = local.emda.lens
test "$(plutil -extract CFBundlePackageType raw "$plist")" = APPL
test "$(plutil -extract CFBundleName raw "$plist")" = Lens
test "$(plutil -extract CFBundleIconFile raw "$plist")" = Lens
test "$(plutil -extract NSPrincipalClass raw "$plist")" = NSApplication
test "$(plutil -extract LSMinimumSystemVersion raw "$plist")" = 14.0
test "$(plutil -extract NSHighResolutionCapable raw "$plist")" = true
test -n "$(plutil -extract CFBundleShortVersionString raw "$plist")"
test -n "$(plutil -extract CFBundleVersion raw "$plist")"
test -n "$(plutil -extract NSLocalNetworkUsageDescription raw "$plist")"
cmp -s bridge.py "$app/Contents/Resources/bridge.py"
cmp -s ../../sdk/python/emda_db.py "$app/Contents/Resources/python/emda_db.py"
cmp -s ../../LICENSE "$app/Contents/Resources/LICENSE"
cmp -s ../../NOTICE "$app/Contents/Resources/NOTICE"
test -z "$(find "$app" -name '__pycache__' -o -name '*.pyc')"
if "$universal"; then
    fat="$(lipo -info "$app/Contents/MacOS/Lens")"
    case "$fat" in
        *arm64*x86_64* | *x86_64*arm64*) ;;
        *)
            echo "test_app.sh: $app is not a universal arm64+x86_64 binary: $fat" >&2
            exit 1
            ;;
    esac
fi
# otool -L repeats a header line per architecture in a fat binary, so keep the
# indented library lines only; thin binaries indent every line after the first.
bad_libs="$(otool -L "$app/Contents/MacOS/Lens" | grep '^[[:space:]]' | awk '{print $1}' \
    | grep -Ev '^(/System/Library/|/usr/lib/)' || true)"
if [ -n "$bad_libs" ]; then
    echo "test_app.sh: Lens links non-system libraries:" >&2
    echo "$bad_libs" >&2
    exit 1
fi

# The relocated app runs with reads of the checkout and access to user profiles denied.
isolated() {
    (cd / && sandbox-exec \
        -p '(version 1)(allow default)(deny file-read* (subpath (param "CHECKOUT")))(deny file-read* file-write* (subpath (param "PROFILES")))' \
        -D "CHECKOUT=$checkout" -D "PROFILES=$profiles" "$@")
}
if isolated /bin/cat "$lens/bridge.py" >/dev/null 2>&1; then
    echo "test_app.sh: the sandbox did not block the checkout" >&2
    exit 1
fi
isolated "$app/Contents/MacOS/Lens" --check-runtime
if "$distribution" || [ -x /opt/homebrew/bin/python3.15 ] || [ -x /usr/local/bin/python3.15 ] \
    || [ -x /Library/Frameworks/Python.framework/Versions/3.15/bin/python3.15 ]; then
    # Finder launches do not inherit shell PATH or EMDA_LENS_PYTHON.
    isolated /usr/bin/env -i HOME="$work/home" PATH=/usr/bin:/bin:/usr/sbin:/sbin \
        "$app/Contents/MacOS/Lens" --check-runtime
fi
isolated "$app/Contents/MacOS/Lens" --check-accessibility
isolated "$app/Contents/MacOS/Lens" --snapshot-theme light --snapshot "$work/light.png"
isolated "$app/Contents/MacOS/Lens" --snapshot-theme dark --snapshot "$work/dark.png"
test -s "$work/light.png"
test -s "$work/dark.png"
for shot in light dark; do
    test "$(sips -g format "$work/$shot.png" | awk '/format:/ {print $2}')" = png
    w="$(sips -g pixelWidth "$work/$shot.png" | awk '/pixelWidth:/ {print $2}')"
    h="$(sips -g pixelHeight "$work/$shot.png" | awk '/pixelHeight:/ {print $2}')"
    test "$w" -ge 1080
    test "$h" -ge 820
done
if cmp -s "$work/light.png" "$work/dark.png"; then
    echo "test_app.sh: light and dark snapshots are identical" >&2
    exit 1
fi

# The Finder icon holds every macOS size, and exporting the artwork is deterministic.
iconutil -c iconset "$app/Contents/Resources/Lens.icns" -o "$work/bundled.iconset"
isolated "$app/Contents/MacOS/Lens" --export-icon "$work/first.iconset"
isolated "$app/Contents/MacOS/Lens" --export-icon "$work/second.iconset"
diff -r "$work/first.iconset" "$work/second.iconset"
for points in 16 32 128 256 512; do
    for scale in 1 2; do
        name="icon_${points}x${points}.png"
        if [ "$scale" = 2 ]; then name="icon_${points}x${points}@2x.png"; fi
        for set in first bundled; do
            test "$(sips -g pixelWidth "$work/$set.iconset/$name" | awk '/pixelWidth/ {print $2}')" \
                = "$((points * scale))"
            test "$(sips -g pixelHeight "$work/$set.iconset/$name" | awk '/pixelHeight/ {print $2}')" \
                = "$((points * scale))"
        done
    done
done

if ! "$distribution"; then
    # Without its SDK or bridge the app fails closed, even with checkout copies or site-packages present.
    broken="$work/broken/Lens.app"
    ditto "$app" "$broken"
    "$python" -m venv --without-pip "$work/venv"
    site="$("$work/venv/bin/python" -I -c 'import sysconfig; print(sysconfig.get_path("purelib"))')"
    mkdir -p "$broken/sdk/python"
    cp ../../sdk/python/emda_db.py "$broken/sdk/python/"
    cp ../../sdk/python/emda_db.py "$site/"
    EMDA_LENS_PYTHON="$work/venv/bin/python" "$broken/Contents/MacOS/Lens" --check-runtime
    rm -r "$broken/Contents/Resources/python"
    if EMDA_LENS_PYTHON="$work/venv/bin/python" "$broken/Contents/MacOS/Lens" --check-runtime; then
        echo "test_app.sh: the app ran without its bundled SDK" >&2
        exit 1
    fi
    nobridge="$work/nobridge/Lens.app"
    ditto "$app" "$nobridge"
    rm "$nobridge/Contents/Resources/bridge.py"
    if "$nobridge/Contents/MacOS/Lens" --check-runtime; then
        echo "test_app.sh: the app ran without its bundled bridge.py" >&2
        exit 1
    fi
fi

# Real TLS server requests through the bridge and SDK inside the moved app.
EMDA_LENS_BRIDGE="$app/Contents/Resources/bridge.py" "$python" -I -B test_bridge.py
# Running it must not have changed the bundle or written bytecode into it.
test -z "$(find "$app" -name '__pycache__' -o -name '*.pyc')"
codesign --verify --deep --strict "$app"
if ! "$distribution"; then
    ./test_distribution.sh "$app"

    # Exercise runtime restrictions without a signing identity or Apple services.
    hardened="$work/hardened/Lens.app"
    ditto "$app" "$hardened"
    codesign --force --sign - --options runtime "$hardened"
    codesign --display --verbose=4 "$hardened" 2>&1 | grep -E '^CodeDirectory .* flags=.*[(,]runtime[,)]'
    isolated "$hardened/Contents/MacOS/Lens" --check-runtime
    isolated "$hardened/Contents/MacOS/Lens" --check-accessibility
    codesign --verify --deep --strict "$hardened"
fi

if [ -n "${LENS_SNAPSHOT_DIR:-}" ]; then
    cp "$work/light.png" "$work/dark.png" "$LENS_SNAPSHOT_DIR/"
fi
if "$distribution"; then
    # Only export the tested bytes. Never overwrite a previous release.
    "$python" -I -S - "$work/Lens.zip" "$output" <<'PYTHON'
from pathlib import Path
import shutil
import sys
import tempfile

archive, output = map(Path, sys.argv[1:])
with tempfile.TemporaryDirectory(dir=output.parent) as staging:
    staged = Path(staging) / "Lens.zip"
    shutil.copyfile(archive, staged)
    output.hardlink_to(staged)
PYTHON
    shasum -a 256 "$output"
fi
echo "Relocated app passed."
