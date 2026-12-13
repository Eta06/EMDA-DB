set -eu
rustc -Vv
rustc --edition=2021 -O -A dead_code probe.rs -o probe
./probe
