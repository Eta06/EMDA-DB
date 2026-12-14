set -eu
for mode in overwrite insert; do
  case "$mode" in overwrite) set -- overwrite ;; insert) set -- ;; esac
  timeout 520 sh multi.sh "$@" >"$mode.jsonl"
  gzip -nf "$mode.jsonl"
  sha256sum "$mode.jsonl.gz"
done
