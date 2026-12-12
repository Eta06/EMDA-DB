#!/bin/sh
# Build and launch Lens. Arguments are passed to the app, e.g. ./run.sh --snapshot lens.png
set -e
cd "$(dirname "$0")"
exec swift run Lens "$@"
