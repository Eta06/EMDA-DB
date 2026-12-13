#!/bin/sh
# Offline tests for verify_distribution.sh. Pass an ad-hoc Lens.app, or run ./package.sh first.
# Real codesign must reject that app. All later checks use stub tools in a copy of the script,
# so this does not prove that a real Developer ID app passes.
set -eu
cd "$(dirname "$0")"
app="${1:-dist/Lens.app}"
team=ABCDE12345
if [ ! -d "$app" ]; then
    echo "test_distribution.sh: no app at $app, run ./package.sh first" >&2
    exit 1
fi
work="$(cd "$(mktemp -d)" && pwd -P)"
trap 'rm -rf "$work"' EXIT

# expect CODE TEXT COMMAND... : check the exit status and that the output contains TEXT.
expect() {
    want="$1" text="$2" code=0
    shift 2
    # A pipe, not a file: files written next to the new stub tools were cut short on macOS 27.
    output="$("$@" 2>&1)" || code=$?
    if [ "$code" != "$want" ] || ! printf '%s\n' "$output" | grep -F -- "$text" >/dev/null; then
        echo "test_distribution.sh: wanted exit $want with '$text', got exit $code from: $*" >&2
        printf '%s\n' "$output" >&2
        exit 1
    fi
}

# Distribution mode never falls back to an ad-hoc rebuild.
expect 2 usage: ./test_app.sh --distribution "$team"
ditto "$app" "$work/adhoc/Lens.app"
expect 1 "not signed as local.emda.lens with a Developer ID" ./test_app.sh --distribution "$team" "$work/adhoc/Lens.app"
test ! -e "$work/adhoc/Lens.zip"

# Arguments.
expect 2 usage: ./verify_distribution.sh
expect 2 usage: ./verify_distribution.sh "$team"
for bad in '' ABCDE1234 ABCDE123456 abcde12345 'ABCDE1234"'; do
    expect 1 "Team ID must be" ./verify_distribution.sh "$bad" "$app"
done
expect 1 "no app bundle" ./verify_distribution.sh "$team" "$work/none.app"

# Real codesign: the local package has a valid seal but no Developer ID, and an edit breaks the seal.
codesign --display --verbose=4 "$app" 2>&1 | grep -qx 'Signature=adhoc'
expect 1 "not signed as local.emda.lens with a Developer ID" ./verify_distribution.sh "$team" "$app"
# codesign must have evaluated the requirement, not refused its syntax.
case "$output" in
    *"failed to satisfy specified code requirement"*) ;;
    *) echo "test_distribution.sh: codesign did not evaluate the requirement: $output" >&2; exit 1 ;;
esac
ditto "$app" "$work/edited.app"
echo >>"$work/edited.app/Contents/Resources/bridge.py"
expect 1 "code signature is not valid" ./verify_distribution.sh "$team" "$work/edited.app"

# Stub tools. CASE selects the one thing that is wrong.
mkdir "$work/stubs" "$work/Lens.app"
cp Info.plist "$work/"
cat >"$work/stubs/codesign" <<'STUB'
#!/bin/sh
case "$CASE:$*" in
    unsealed:*--deep*) exit 1 ;;
    undisplayable:--display*) exit 1 ;;
    noruntime:--display*) flags='0x0(none)' ;;
    manyflags:--display*) flags='0x12000(library-validation,runtime)' ;;
    *:--display*) flags='0x10000(runtime)' ;;
    *-R=*'identifier "local.emda.lens"'*'subject.OU] = "ABCDE12345"'*) exit 0 ;;
    *-R=*) exit 3 ;;
    *) exit 0 ;;
esac
# The path line must not count as the runtime flag.
echo "Executable=/flags=0x10000(runtime) /Lens" >&2
echo "CodeDirectory v=20500 size=1 flags=$flags hashes=1+7 location=embedded" >&2
STUB
cat >"$work/stubs/xcrun" <<'STUB'
#!/bin/sh
case "$CASE:$*" in
    nostapler:--find*) exit 72 ;;
    unstapled:stapler*) exit 65 ;;
esac
STUB
cat >"$work/stubs/spctl" <<'STUB'
#!/bin/sh
case "$CASE:$*" in
    disabled:--status) echo "assessments disabled"; exit 0 ;;
    *:--status) echo "assessments enabled"; exit 0 ;;
    rejected:*) echo "Lens.app: rejected" >&2; exit 3 ;;
    unnotarized:*) source="Developer ID" ;;
    *) source="Notarized Developer ID" ;;
esac
printf 'Lens.app: accepted\nsource=%s\n' "$source" >&2
STUB
chmod +x "$work/stubs/"*
sed -e "s|^codesign=.*|codesign='$work/stubs/codesign'|" \
    -e "s|^spctl=.*|spctl='$work/stubs/spctl'|" \
    -e "s|^xcrun=.*|xcrun='$work/stubs/xcrun'|" verify_distribution.sh >"$work/verify.sh"
test "$(grep -c "='$work/stubs/" "$work/verify.sh")" = 3
stubbed() {
    expect "$2" "$3" env CASE="$1" sh "$work/verify.sh" "${4:-$team}" "$work/Lens.app"
}
stubbed good 0 "Distribution checks passed"
stubbed manyflags 0 "Distribution checks passed"
stubbed good 1 "not signed as local.emda.lens" ZZZZZ99999
stubbed unsealed 1 "code signature is not valid"
stubbed undisplayable 1 "cannot read the code signature"
stubbed noruntime 1 "hardened runtime is not enabled"
stubbed nostapler 1 "missing required tool stapler"
stubbed unstapled 1 "no valid notarization ticket"
stubbed disabled 1 "Gatekeeper is not enabled"
stubbed rejected 1 "Gatekeeper rejected"
stubbed unnotarized 1 "did not accept the app as notarized"
for tool in codesign spctl xcrun; do
    mv "$work/stubs/$tool" "$work/hidden"
    stubbed good 1 "missing required tool $work/stubs/$tool"
    mv "$work/hidden" "$work/stubs/$tool"
done
echo "Distribution verifier tests passed."
