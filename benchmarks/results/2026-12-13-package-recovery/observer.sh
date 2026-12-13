set -eu
# Run on the independent observer host, with the unpacked archive in this directory.
host=$1
lab=$2
case "$lab" in /var/tmp/emda-run82.*) ;; *) exit 1;; esac
case "$lab" in *[!a-zA-Z0-9./-]*|*/../*|*/..) exit 1;; esac
server=emda-db-0.9.0-x86_64-unknown-linux-gnu/bin/emda-server
digest=$(shasum -a 256 "$server" | cut -d ' ' -f1)
ssh "$host" "set -e; cd '$lab'; mkdir -m 700 observer; mkdir observer/scripts; install -d -m 700 -o 65534 -g 65534 observer/state"
scp -q isolate.py "$host:$lab/observer/scripts/observer_process_drill.py"
python3.15 -B mac/scripts/observer_process_drill.py run "/pkg/$server" "$digest" "$host" "$lab/observer" "$PWD/receipt" >observer.jsonl
