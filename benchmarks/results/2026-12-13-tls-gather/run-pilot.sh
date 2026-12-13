set -eu
ab() {
  label=$1
  shift
  python3 -B gather_ab.py --binary server --sdk sdk/python --work work "$@" > "$label.jsonl"
}
sha256sum server gather.patch gather_ab.py
ab smoke --cycles 1 --ops 512 --clients 4
ab sustained --cycles 1 --ops 2048 --clients 4 1
ab sporadic --cycles 1 --ops 2048 --clients 4 --think-us 1000
ab deletes --cycles 1 --ops 2048 --clients 4 --value-bytes 4096 --deletes
ab repeat --cycles 2 --ops 4096 --clients 4
ab repeat-deletes --cycles 2 --ops 4096 --clients 4 --value-bytes 4096 --deletes
