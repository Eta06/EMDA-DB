#!/bin/bash
# Run only in an isolated disposable Linux container with synthetic files.
set -euo pipefail
case ${1:-} in valid|invalid) name=$1 ;; *) exit 2 ;; esac
[[ -f $name.json && $(id -u) != 0 ]]
if [[ ${2:-} != inner ]]; then
    exec xvfb-run -a dbus-run-session -- bash "$0" "$name" inner
fi
[[ $DISPLAY == :* && -n $DBUS_SESSION_BUS_ADDRESS ]]
rm -f speech.log
export LANG=C.UTF-8 GTK_MODULES=gail:atk-bridge MOZ_ENABLE_WAYLAND=0
export XDG_RUNTIME_DIR=$(mktemp -d)
export MOZ_ACCESSIBILITY_ATSPI=1
profile=$(mktemp -d)
cat > "$profile/user.js" <<'PREF'
user_pref("accessibility.force_disabled", -1);
user_pref("browser.shell.checkDefaultBrowser",false);
user_pref("browser.startup.homepage_override.mstone","ignore");
user_pref("browser.aboutwelcome.enabled",false);
user_pref("datareporting.policy.dataSubmissionPolicyBypassNotification",true);
user_pref("browser.startup.firstrunSkipsHomepage",true);
user_pref("widget.use-xdg-desktop-portal.file-picker",0);
PREF
openbox >wm.log 2>&1 &
speech-dispatcher -d
orca --debug-file="$PWD/speech.log" > orca.log 2>&1 &
reader=$!
sleep 3
firefox-esr --no-remote --profile "$profile" "file://$PWD/$(echo emda-*/index.html)" >ff.log 2>&1 &
sleep 6
xdotool getactivewindow getwindowname
for i in 1 2 3; do xdotool key Tab; sleep .7; done
(
  xdotool key Return
  sleep 1
  xdotool getactivewindow getwindowname
  xdotool getactivewindow getwindowname | grep -q "^File Upload"
  xdotool key ctrl+l
  sleep .3
  xdotool type --delay 30 "$PWD/$name.json"
  sleep .5
  xdotool key Return
  sleep 3
  xdotool getactivewindow getwindowname
)
for i in 1 2 3; do xdotool key Tab; sleep .7; done
kill -TERM "$reader"
sleep 1

python3 - "$name" <<'CHECK'
from pathlib import Path
import sys

speech = [line.split("SPEECH OUTPUT: ", 1)[1] for line in
          Path("speech.log").read_text().splitlines() if "SPEECH OUTPUT: " in line]
success = "Imported 5 projects"
failure = "Nothing was imported invalid.json: Invalid JSON syntax"
valid = sys.argv[1] == "valid"
steps = ["Appearance: System", "Import button", "Choose JSON files button"]
steps += (["Search projects entry", success, "All statuses", "table with 6 rows 7 columns",
           "free-catalog-kv"] if valid else ["alert.", failure])
for phrase, count in [(success, int(valid)), (failure, int(not valid))]:
    if sum(phrase in line for line in speech) != count:
        raise SystemExit(f"Expected {count} announcements containing {phrase}")
remaining = iter(speech)
for phrase in steps:
    if not any(phrase in line for line in remaining):
        raise SystemExit(f"Missing or out of order: {phrase}")
    print(phrase)
CHECK
