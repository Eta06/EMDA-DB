#!/bin/sh
# Check a Lens.app that was already signed with a Developer ID, notarized and stapled.
# It never signs, submits or changes anything. Any missing tool or failed check is a rejection.
set -eu
PATH=/usr/bin:/bin:/usr/sbin:/sbin
LC_ALL=C
export PATH LC_ALL
codesign=/usr/bin/codesign
spctl=/usr/sbin/spctl
xcrun=/usr/bin/xcrun

fail() {
    echo "verify_distribution.sh: $1" >&2
    exit 1
}

if [ $# -ne 2 ]; then
    echo "usage: verify_distribution.sh TEAM_ID /path/to/Lens.app" >&2
    exit 2
fi
team="$1"
# The Team ID goes into a code requirement below, so allow nothing but its exact form.
case "$team" in
    *[!A-Z0-9]*) fail "the Team ID must be 10 capital letters or digits" ;;
    ??????????) ;;
    *) fail "the Team ID must be 10 capital letters or digits" ;;
esac
[ -d "$2" ] || fail "no app bundle at $2"
app="$(cd -- "$2" && pwd -P)"
for tool in "$codesign" "$spctl" "$xcrun"; do
    [ -x "$tool" ] || fail "missing required tool $tool"
done
identifier="$(plutil -extract CFBundleIdentifier raw "$(dirname -- "$0")/Info.plist")" \
    || fail "cannot read the expected bundle identifier"

"$codesign" --verify --deep --strict "$app" || fail "the code signature is not valid"

# Apple's Developer ID rule (intermediate and leaf certificate markers), this team, this app.
requirement="identifier \"$identifier\" and anchor apple generic"
requirement="$requirement and certificate 1[field.1.2.840.113635.100.6.2.6] exists"
requirement="$requirement and certificate leaf[field.1.2.840.113635.100.6.1.13] exists"
requirement="$requirement and certificate leaf[subject.OU] = \"$team\""
"$codesign" --verify --strict -R="$requirement" "$app" \
    || fail "not signed as $identifier with a Developer ID of team $team"

details="$("$codesign" --display --verbose=4 "$app" 2>&1)" || fail "cannot read the code signature"
printf '%s\n' "$details" | grep -Eq '^CodeDirectory .* flags=0x[0-9a-f]+\(([a-z-]+,)*runtime(,[a-z-]+)*\) ' \
    || fail "the hardened runtime is not enabled"

"$xcrun" --find stapler >/dev/null || fail "missing required tool stapler (install Xcode or its Command Line Tools)"
"$xcrun" stapler validate "$app" || fail "no valid notarization ticket is stapled"

# With Gatekeeper off, spctl accepts everything.
status="$("$spctl" --status 2>&1)" || fail "Gatekeeper is not enabled on this Mac"
[ "$status" = "assessments enabled" ] || fail "Gatekeeper is not enabled on this Mac"
assessment="$("$spctl" --assess --type execute --verbose=2 "$app" 2>&1)" \
    || fail "Gatekeeper rejected the app: $assessment"
printf '%s\n' "$assessment" | grep -qx 'source=Notarized Developer ID' \
    || fail "Gatekeeper did not accept the app as notarized: $assessment"

echo "Distribution checks passed for $app (team $team)."
