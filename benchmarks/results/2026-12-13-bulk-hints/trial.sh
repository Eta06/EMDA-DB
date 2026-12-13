set -eu
for args in "64 16" "64 32" "64 64" "256 16";do
 set -- $args
 date -u
 python3 -B run.py "$@" 2 > "$1-$2.jsonl"
 sha256sum "$1-$2.jsonl"
done
python3 -B analyze.py "$(sha256sum economy_index_bench | cut -d' ' -f1)" *.jsonl
