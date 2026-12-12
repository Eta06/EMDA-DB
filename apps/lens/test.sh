#!/bin/sh
set -eu
cd "$(dirname "$0")"
plugins="$(xcode-select -p)/usr/lib/swift/host/plugins/testing"
if [ -d "$plugins" ]; then
  swift test -Xswiftc -plugin-path -Xswiftc "$plugins"
else
  swift test
fi
"${EMDA_LENS_PYTHON:-python3.15}" -I test_bridge.py
