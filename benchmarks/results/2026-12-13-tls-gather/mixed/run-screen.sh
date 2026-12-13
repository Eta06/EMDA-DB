set -eu
sha256sum server gather_mixed.py
for pattern in steady burst depart; do
  python3 -B gather_mixed.py --binary server --sdk sdk/python --work work --profiles ordinary \
      --pattern "$pattern" --clients 4 --cycles 1 --ops 4000 > "mixed-$pattern.jsonl"
done
