set -eu
for spec in 'steady 4 4000 3' 'burst 4 4000 1' 'depart 4 4000 1' 'steady 1 1000 1'; do
    set -- $spec
    date -u
    echo "$spec"
    python3 -B gather_mixed.py --binary server --sdk sdk/python --work work --profiles ordinary --pattern "$1" --clients "$2" --ops "$3" --cycles "$4" > "$1-$2.jsonl"
done
date -u
sha256sum *.jsonl > SHA256SUMS
