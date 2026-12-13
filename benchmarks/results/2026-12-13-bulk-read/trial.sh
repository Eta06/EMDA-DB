set -eu
python3 -B run.py --prepare
for args in "64 64 2" "256 64 2" "64 256 2" "64 16 2";do
 set -- $args
 date -u
 python3 -B run.py "$@" > "$1-$2.jsonl"
 sha256sum "$1-$2.jsonl"
done
