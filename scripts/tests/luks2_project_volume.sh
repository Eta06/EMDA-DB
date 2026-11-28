#!/usr/bin/env bash
# Run on a disposable Linux host with dm-crypt, cryptsetup, ext4 and sudo.
set -euo pipefail
binary=$(realpath "${1:?pass the Linux emda-server binary}")
[[ -x "$binary" ]]
cryptsetup=${CRYPTSETUP:-$(command -v cryptsetup)}
scratch=$(mktemp -d /tmp/emda-luks2.XXXXXXXX)
volume="$scratch/projects/app"
mapper="emda-luks2-${scratch##*.}"
loop=''
mapped=false
server_pid=''
stop_server() {
    if [[ -n "$server_pid" ]]; then
        kill -TERM "$server_pid" 2>/dev/null || true
        wait "$server_pid" || true
        server_pid=''
    fi
}
cleanup() {
    stop_server
    if mountpoint -q "$volume"; then sudo -n umount "$volume" || return 1; fi
    if [[ "$mapped" == true ]]; then sudo -n "$cryptsetup" close "$mapper" || return 1; fi
    if [[ -n "$loop" ]]; then sudo -n losetup -d "$loop" || return 1; fi
    rm -rf -- "$scratch"
}
trap cleanup EXIT

umask 077
mkdir -p "$volume"
head -c 32 /dev/urandom >"$scratch/key"
head -c 32 /dev/urandom >"$scratch/wrong-key"
truncate -s 48M "$scratch/disk.img"
loop=$(sudo -n losetup --find --show "$scratch/disk.img")
sudo -n "$cryptsetup" luksFormat --type luks2 --batch-mode --pbkdf pbkdf2 \
    --iter-time 50 --key-file "$scratch/key" "$loop"
uuid=$(sudo -n "$cryptsetup" luksUUID "$loop")
open_volume() {
    sudo -n "$cryptsetup" open --key-file "$scratch/key" "$loop" "$mapper"
    mapped=true
}
open_volume
sudo -n mkfs.ext4 -q -m 0 "/dev/mapper/$mapper"
sudo -n mount -o nodev,nosuid,noexec "/dev/mapper/$mapper" "$volume"
sudo -n chown "$(id -u):$(id -g)" "$volume"
chmod 0700 "$volume"

openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
    -addext subjectAltName=DNS:localhost -keyout "$scratch/tls-key.pem" \
    -out "$scratch/tls-cert.pem" 2>/dev/null
python3 - "$scratch" "$uuid" <<'PY'
import hashlib
import json
import pathlib
import sys

root = pathlib.Path(sys.argv[1])
project = {
    "id": "app", "max_in_flight": 2, "max_live_keys_per_store": 128,
    "data_log_bytes": 65536, "sql_log_bytes": 65536,
    "max_volume_bytes": 48 * 1024 * 1024, "luks2_volume_uuid": sys.argv[2],
    "credentials": [{
        "id": "operator", "role": "admin", "expires_unix_seconds": 4102444800,
        "token_sha256": hashlib.sha256(bytes([1]) * 32).hexdigest(),
    }],
}
config = {
    "bind": "127.0.0.1:0", "data_root": str(root / "projects"),
    "tls_cert": str(root / "tls-cert.pem"), "tls_key": str(root / "tls-key.pem"),
    "require_hybrid_kex": False, "max_connections": 8, "timeout_ms": 3000,
    "projects": [project],
}
(root / "server.json").write_text(json.dumps(config))
project["luks2_volume_uuid"] = "00000000-0000-0000-0000-000000000000"
(root / "wrong-uuid.json").write_text(json.dumps(config))
PY

refuse_startup() {
    local config=$1 expected=$2 status=0
    timeout 5 "$binary" "$config" >"$scratch/refusal" 2>&1 || status=$?
    if [[ "$status" != 1 ]] || ! grep -Fq "$expected" "$scratch/refusal"; then
        cat "$scratch/refusal" >&2
        return 1
    fi
}
refuse_startup "$scratch/wrong-uuid.json" "does not match its LUKS2 UUID"
[[ ! -e "$volume/data/records.log" ]]

exercise_store() {
    local phase=$1 port=''
    "$binary" "$scratch/server.json" >"$scratch/server.out" 2>"$scratch/server.err" &
    server_pid=$!
    for ((attempt=0; attempt<100; attempt++)); do
        port=$(sed -n 's/^READY 127\.0\.0\.1:\([0-9]*\)$/\1/p' "$scratch/server.out")
        [[ -z "$port" ]] || break
        kill -0 "$server_pid" 2>/dev/null || break
        sleep 0.05
    done
    if [[ -z "$port" ]]; then cat "$scratch/server.err" >&2; return 1; fi
    python3 - "$scratch" "$port" "$phase" <<'PY'
import json
import pathlib
import socket
import ssl
import struct
import sys

root, port, phase = sys.argv[1:]
context = ssl.create_default_context(cafile=str(pathlib.Path(root) / "tls-cert.pem"))
context.minimum_version = ssl.TLSVersion.TLSv1_3

def send(op, **fields):
    request = json.dumps({
        "version": 1, "project": "app", "credential": "operator", "token": "01" * 32,
        "operation": {"op": op, **fields},
    }).encode()
    with socket.create_connection(("127.0.0.1", int(port)), timeout=3) as tcp:
        with context.wrap_socket(tcp, server_hostname="localhost") as conn:
            conn.sendall(struct.pack("!I", len(request)) + request)
            with conn.makefile("rb") as response:
                length, = struct.unpack("!I", response.read(4))
                result = json.loads(response.read(length))
                assert result["ok"], result
                return result["result"]

marker = b"emda-luks2-test-marker-9071bd97-12eb-472a-a413-f64e9bad7009"
assert send("project_status")["luks2_volume_required"]
if phase == "write":
    send("kv_put", key="probe", value_hex=marker.hex())
    assert marker in (pathlib.Path(root) / "projects/app/data/records.log").read_bytes()
assert send("kv_get", key="probe") == marker.hex()
PY
    stop_server
}

exercise_store write
sudo -n umount "$volume"
sudo -n "$cryptsetup" close "$mapper"
mapped=false
refuse_startup "$scratch/server.json" "bounded projects require a dedicated filesystem"
if sudo -n "$cryptsetup" open --test-passphrase --key-file "$scratch/wrong-key" "$loop"; then
    echo "LUKS2 accepted the wrong key" >&2
    exit 1
fi
if grep -aFq 'emda-luks2-test-marker-9071bd97-12eb-472a-a413-f64e9bad7009' "$scratch/disk.img"; then
    echo "The plaintext marker was found in the backing image" >&2
    exit 1
fi
open_volume
sudo -n mount -o nodev,nosuid,noexec "/dev/mapper/$mapper" "$volume"
exercise_store read
printf '%s\n' "LUKS2 project volume verification passed"
