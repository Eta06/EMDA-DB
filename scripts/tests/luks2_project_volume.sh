#!/usr/bin/env bash
# Run on a disposable Linux host with dm-crypt, cryptsetup, ext4 and sudo.
# Scope, evidence and limitations: docs/LUKS2_DRILL.md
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
marker='emda-luks2-test-marker-9071bd97-12eb-472a-a413-f64e9bad7009'
sql_marker='emda-luks2-sql-marker-4c1e6a52-0d7f-4b55-9a53-2f4be1a0c6d8'
fail() {
    printf '%s\n' "$1" >&2
    exit 1
}
stop_server() {
    if [[ -n "$server_pid" ]]; then
        kill -TERM "$server_pid" 2>/dev/null || true
        wait "$server_pid" || true
        server_pid=''
    fi
}
retained() {
    printf 'cleanup incomplete: kept %s (mapper %s, loop %s)\n' \
        "$scratch" "$mapper" "${loop:-none}" >&2
}
# Never delete scratch while anything below it may still be mounted or attached.
cleanup() {
    stop_server
    if mountpoint -q "$volume"; then
        sudo -n umount "$volume" || { retained; return 1; }
    fi
    if [[ "$mapped" == true ]]; then
        sudo -n "$cryptsetup" close "$mapper" || { retained; return 1; }
        mapped=false
    fi
    if [[ -n "$loop" ]]; then
        sudo -n losetup -d "$loop" || { retained; return 1; }
        loop=''
    fi
    rm -rf --one-file-system -- "$scratch"
}
trap cleanup EXIT

umask 077
mkdir -p "$volume"
# LUKS2 and archive keys stay outside the project volume.
for key in key wrong-key archive.key wrong-archive.key; do
    head -c 32 /dev/urandom >"$scratch/$key"
done
truncate -s 48M "$scratch/disk.img"
loop=$(sudo -n losetup --find --show "$scratch/disk.img")
sudo -n "$cryptsetup" luksFormat --type luks2 --batch-mode --pbkdf pbkdf2 \
    --iter-time 50 --key-file "$scratch/key" "$loop"
uuid=$(sudo -n "$cryptsetup" luksUUID "$loop")
open_volume() {
    sudo -n "$cryptsetup" open --key-file "$scratch/key" "$loop" "$mapper"
    mapped=true
}
mount_volume() {
    sudo -n mount -o nodev,nosuid,noexec "/dev/mapper/$mapper" "$volume"
}
lock_volume() {
    sudo -n umount "$volume"
    sudo -n "$cryptsetup" close "$mapper"
    mapped=false
}
open_volume
sudo -n mkfs.ext4 -q -m 0 "/dev/mapper/$mapper"
mount_volume
sudo -n chown "$(id -u):$(id -g)" "$volume"
chmod 0700 "$volume"

# Record what was exercised alongside the result.
sha256sum "$binary"
"$binary" --version
uname -srm
"$cryptsetup" --version
findmnt -no SOURCE,FSTYPE,OPTIONS --target "$volume"

openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
    -addext subjectAltName=DNS:localhost -keyout "$scratch/tls-key.pem" \
    -out "$scratch/tls-cert.pem" 2>/dev/null
python3 - "$scratch" "$uuid" <<'CONFIG'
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
economy = {**project, "economy_data_bytes": 4 << 20, "economy_documents": True,
           "economy_sql": True}
(root / "economy.json").write_text(json.dumps({**config, "projects": [economy]}))
project["luks2_volume_uuid"] = "00000000-0000-0000-0000-000000000000"
(root / "wrong-uuid.json").write_text(json.dumps(config))

jobs = {
    "backup": {"max_file_bytes": 1 << 20, "max_log_scan_bytes": 1 << 20},
    "restore": {"max_log_bytes": 65536, "max_log_scan_bytes": 1 << 20},
}
for store in ("data", "sql"):
    for operation, limits in jobs.items():
        job = {"store": store, "name": "drill", "job": {"operation": operation, **limits}}
        (root / f"{operation}-{store}.json").write_text(json.dumps(job))
# Economy keeps KV, documents and SQL in the data store's single log.
jobs["restore"]["max_log_bytes"] = 1 << 20
for operation, limits in jobs.items():
    job = {"store": "data", "name": "economy", "job": {"operation": operation, **limits}}
    (root / f"{operation}-economy.json").write_text(json.dumps(job))
CONFIG

# refuse <expected message> <emda-server arguments...>
refuse() {
    local expected=$1 status=0
    shift
    timeout 10 "$binary" "$@" >"$scratch/refusal" 2>&1 || status=$?
    if [[ "$status" != 1 ]] || ! grep -Fq -- "$expected" "$scratch/refusal"; then
        printf 'expected refusal "%s", got exit %s\n' "$expected" "$status" >&2
        cat "$scratch/refusal" >&2
        return 1
    fi
}
# maintain <backup|restore>-<data|sql|economy> [server|economy]
maintain() {
    timeout 60 "$binary" project-maintenance \
        "$scratch/${2:-server}.json" "$scratch/$1.json" "$scratch/archive.key"
}
# fingerprint <path...>: every entry's identity, mode, content and attributes.
fingerprint() {
    python3 - "$@" <<'FINGERPRINT'
import hashlib
import os
import stat
import sys

def unreadable(error):
    raise error

def describe(path):
    info = os.lstat(path)
    content = ""
    if stat.S_ISLNK(info.st_mode):
        content = os.readlink(path)
    elif stat.S_ISREG(info.st_mode):
        with open(path, "rb") as file:
            content = hashlib.sha256(file.read()).hexdigest()
    # The Linux commit witness can live in an extended attribute.
    attributes = []
    if hasattr(os, "listxattr"):
        attributes = [(name, os.getxattr(path, name, follow_symlinks=False).hex())
                      for name in sorted(os.listxattr(path, follow_symlinks=False))]
    print([path, info.st_ino, oct(info.st_mode), info.st_uid, info.st_nlink,
           content, attributes])

for root in sys.argv[1:]:
    describe(root)
    if not stat.S_ISDIR(os.lstat(root).st_mode):
        continue
    for folder, folders, files in os.walk(root, onerror=unreadable):
        # mkfs leaves this root-owned; the operator and server cannot read it.
        if "lost+found" in folders:
            folders.remove("lost+found")
        folders.sort()
        for name in sorted(folders + files):
            describe(os.path.join(folder, name))
FINGERPRINT
}
# refuse_unchanged <expected message> <emda-server arguments...>
refuse_unchanged() {
    local before after
    before=$(fingerprint "$volume")
    refuse "$@"
    after=$(fingerprint "$volume")
    [[ -n "$before" && "$before" == "$after" ]] || fail "a refusal changed the project volume: $1"
}
refuse "does not match its LUKS2 UUID" "$scratch/wrong-uuid.json"
[[ ! -e "$volume/data/records.log" ]] || fail "a refused startup created a log"

# exercise_store <phase> [server|economy]
exercise_store() {
    local phase=$1 profile=${2:-server} port=''
    "$binary" "$scratch/$profile.json" >"$scratch/server.out" 2>"$scratch/server.err" &
    server_pid=$!
    for ((attempt=0; attempt<100; attempt++)); do
        port=$(sed -n 's/^READY 127\.0\.0\.1:\([0-9]*\)$/\1/p' "$scratch/server.out")
        [[ -z "$port" ]] || break
        kill -0 "$server_pid" 2>/dev/null || break
        sleep 0.05
    done
    if [[ -z "$port" ]]; then cat "$scratch/server.err" >&2; return 1; fi
    python3 - "$scratch" "$port" "$phase" "$marker" "$sql_marker" \
        "$profile" <<'CLIENT'
import json
import pathlib
import socket
import ssl
import struct
import sys

root, port, phase, marker, sql_marker, profile = sys.argv[1:]
root = pathlib.Path(root)
context = ssl.create_default_context(cafile=str(root / "tls-cert.pem"))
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

def insert_row(row, label):
    send("sql", statement="INSERT INTO items VALUES (?, ?)", params=[row, label])

def check(kv, documents, rows):
    """Require exactly this content, including the absence of other keys."""
    listed = send("kv_keys", prefix="", after=None, limit=100)
    assert listed == {"keys": sorted(kv), "next_after": None}, listed
    for key, value in kv.items():
        assert send("kv_get", key=key) == value, key
    for number in ("1", "2", "3"):
        found = send("document_get", collection="items", id=number)
        assert found == documents.get(number), (number, found)
    found = send("sql_read", statement="SELECT id, label FROM items ORDER BY id")["rows"]
    assert found == rows, found

# The state captured by the backup.
kv = {"binary": "00ff10", "probe": marker.encode().hex()}
documents = {"1": {"name": "İstanbul"}}
rows = [[1, sql_marker], [2, "İstanbul"]]

assert send("project_status")["luks2_volume_required"]
assert ("economy_admission" in send("project_status")) == (profile == "economy")
if phase == "write":
    for key, value in kv.items():
        send("kv_put", key=key, value_hex=value)
    send("kv_put", key="deleted", value_hex="01")
    send("kv_delete", key="deleted")
    send("document_create", collection="items", schema={"fields": []})
    send("document_insert", collection="items", id="1", document=documents["1"])
    send("sql", statement="CREATE TABLE items (id INTEGER PRIMARY KEY, label TEXT)")
    for row in rows:
        insert_row(*row)
    assert marker.encode() in (root / "projects/app/data/records.log").read_bytes()
    sql_store = "data" if profile == "economy" else "sql"
    assert sql_marker.encode() in (root / f"projects/app/{sql_store}/records.log").read_bytes()
    if profile == "economy":
        assert not list((root / "projects/app/sql").iterdir()), "economy wrote a SQL store"
    check(kv, documents, rows)
elif phase in ("mutate", "mutated"):
    # Later writes that a restore of the earlier backup must not contain.
    if phase == "mutate":
        send("kv_delete", key="binary")
        send("kv_put", key="after-backup", value_hex="02")
        send("document_insert", collection="items", id="2", document={"late": True})
        send("sql", statement="DELETE FROM items WHERE id = 2")
        insert_row(3, "after-backup")
    del kv["binary"]
    kv["after-backup"] = "02"
    documents["2"] = {"late": True}
    check(kv, documents, [rows[0], [3, "after-backup"]])
elif phase in ("restored", "reopen"):
    if phase == "restored":
        check(kv, documents, rows)
        send("kv_put", key="after-restore", value_hex="03")
        send("document_insert", collection="items", id="3", document={"restored": True})
        insert_row(4, "after-restore")
    kv["after-restore"] = "03"
    documents["3"] = {"restored": True}
    check(kv, documents, rows + [[4, "after-restore"]])
else:
    raise SystemExit(f"unknown phase {phase}")
CLIENT
    stop_server
}

# assert_on_volume <path...>: private entries on the mounted project filesystem.
assert_on_volume() {
    python3 - "$volume" "$@" <<'PLACEMENT'
import os
import sys

volume, *paths = sys.argv[1:]
device = os.stat(volume).st_dev
assert device != os.stat(os.path.dirname(volume)).st_dev, "volume is not mounted"
for path in paths:
    info = os.lstat(path)
    assert info.st_dev == device, f"off the project volume: {path}"
    assert info.st_uid == os.geteuid() and not info.st_mode & 0o077, f"not private: {path}"
PLACEMENT
}

# Call only while the volume is locked: covers the raw image and everything else.
assert_no_plaintext_outside_volume() {
    local status=0
    grep -aRFq -e "$marker" -e "$sql_marker" -- "$scratch" || status=$?
    [[ "$status" == 1 ]] || fail "plaintext marker found outside the volume, or the scan failed"
}

exercise_store write
refuse "does not match its LUKS2 UUID" project-maintenance \
    "$scratch/wrong-uuid.json" "$scratch/backup-data.json" "$scratch/archive.key"
[[ ! -e "$volume/archives" ]] || fail "refused maintenance created an archive directory"

maintain backup-data
maintain backup-sql
for store in data sql; do
    archive="$volume/archives/$store-drill.emda"
    assert_on_volume "$volume/archives" "$archive"
    status=0
    grep -aFq -e "$marker" -e "$sql_marker" -- "$archive" || status=$?
    [[ "$status" == 1 ]] || fail "$store archive holds plaintext or cannot be scanned"
done
exercise_store mutate

lock_volume
refuse "bounded projects require a dedicated filesystem" "$scratch/server.json"
refuse "maintenance requires a dedicated project filesystem" project-maintenance \
    "$scratch/server.json" "$scratch/restore-data.json" "$scratch/archive.key"
[[ -z "$(ls -A "$volume")" ]] || fail "the locked volume's mount point is no longer empty"
status=0
sudo -n "$cryptsetup" open --test-passphrase --key-file "$scratch/wrong-key" "$loop" || status=$?
[[ "$status" == 2 ]] || fail "expected LUKS2 to reject the wrong key, got exit $status"
assert_no_plaintext_outside_volume
open_volume
mount_volume
exercise_store mutated

# Rejected restores publish nothing and leave the stores and archives unchanged.
(cd "$volume" && sha256sum data/records.log data/commit.state sql/records.log \
    sql/commit.state archives/data-drill.emda archives/sql-drill.emda) >"$scratch/unchanged"
assert_nothing_restored() {
    [[ -d "$volume/recovery" ]] || fail "recovery directory is missing"
    [[ -z "$(ls -A "$volume/recovery")" ]] || fail "a rejected restore published files"
}
for store in data sql; do
    refuse "encrypted backup authentication or cryptography failed" project-maintenance \
        "$scratch/server.json" "$scratch/restore-$store.json" "$scratch/wrong-archive.key"
    assert_nothing_restored
    refuse "No such file or directory" project-maintenance \
        "$scratch/server.json" "$scratch/restore-$store.json" "$scratch/absent-archive.key"
    assert_nothing_restored
done
(cd "$volume" && sha256sum --check --quiet "$scratch/unchanged")

maintain restore-data
maintain restore-sql
(cd "$volume" && sha256sum --check --quiet "$scratch/unchanged")
for store in data sql; do
    restored="$volume/recovery/$store-drill"
    assert_on_volume "$volume/recovery" "$restored" "$restored/records.log"
done

# Operator activation: keep the replaced stores and rename on the same filesystem.
for store in data sql; do
    [[ ! -e "$volume/retired-$store" ]] || fail "retired-$store already exists"
    mv -- "$volume/$store" "$volume/retired-$store"
    mv -- "$volume/recovery/$store-drill" "$volume/$store"
done
exercise_store restored
lock_volume
assert_no_plaintext_outside_volume
open_volume
mount_volume
exercise_store reopen
echo "ordinary backup, restore and reopen passed"

# Same volume and project, with the economy profile and fresh stores.
economy_drill() {
    local archive="$volume/archives/data-economy.emda" data="$volume/data" status=0
    local restored="$volume/recovery/data-economy" kept="$volume/archives/kept.emda"
    local before after
    # rebuild_refused <expected message> <directory>
    rebuild_refused() { refuse_unchanged "$1" rebuild-economy-data "$2"; }
    restore_refused() {
        refuse_unchanged "$1" project-maintenance \
            "$scratch/economy.json" "$scratch/restore-economy.json" "$scratch/${2:-archive.key}"
    }

    # Ordinary stores are never converted.
    refuse_unchanged "economy data must be prepared" "$scratch/economy.json"
    for store in data sql; do
        [[ ! -e "$volume/ordinary-$store" ]] || fail "ordinary-$store already exists"
        mv -- "$volume/$store" "$volume/ordinary-$store"
    done

    exercise_store write economy
    maintain backup-economy economy
    assert_on_volume "$volume/archives" "$archive"
    grep -aFq -e "$marker" -e "$sql_marker" -- "$archive" || status=$?
    [[ "$status" == 1 ]] || fail "economy archive holds plaintext or cannot be scanned"
    exercise_store mutate economy

    lock_volume
    refuse "bounded projects require a dedicated filesystem" "$scratch/economy.json"
    refuse "maintenance requires a dedicated project filesystem" project-maintenance \
        "$scratch/economy.json" "$scratch/restore-economy.json" "$scratch/archive.key"
    refuse "No such file or directory" rebuild-economy-data "$data"
    [[ -z "$(ls -A "$volume")" ]] || fail "the locked volume's mount point is no longer empty"
    assert_no_plaintext_outside_volume
    open_volume
    mount_volume
    exercise_store mutated economy

    restore_refused "encrypted backup authentication or cryptography failed" wrong-archive.key
    restore_refused "No such file or directory" absent-archive.key
    mv -- "$archive" "$kept"
    ln -s kept.emda "$archive"
    restore_refused "archive is outside the project boundary"
    rm -- "$archive"
    mv -- "$kept" "$archive"
    mkdir "$scratch/outside"
    mv -- "$volume/recovery" "$volume/recovery-kept"
    ln -s "$scratch/outside" "$volume/recovery"
    restore_refused "maintenance directory is outside the project boundary"
    [[ -z "$(ls -A "$scratch/outside")" ]] || fail "a refused restore wrote outside the volume"
    rm -- "$volume/recovery"
    mv -- "$volume/recovery-kept" "$volume/recovery"
    [[ -z "$(ls -A "$volume/recovery")" ]] || fail "a rejected restore published files"

    before=$(fingerprint "$data" "$archive")
    maintain restore-economy economy
    after=$(fingerprint "$data" "$archive")
    [[ "$before" == "$after" ]] || fail "the economy restore changed the live store or archive"
    assert_on_volume "$volume/recovery" "$restored" "$restored/records.log"

    # The selection records an absolute path, so rebuild only after activation.
    [[ ! -e "$volume/retired-economy" ]] || fail "retired-economy already exists"
    mv -- "$data" "$volume/retired-economy"
    mv -- "$restored" "$data"
    refuse_unchanged "economy data must be prepared" "$scratch/economy.json"
    local unsafe="directories must be real, private directories"
    local unexpected="directory must hold only the private, unlinked"
    ln -s data "$volume/data-link"
    rebuild_refused "$unsafe" "$volume/data-link"
    rebuild_refused "$unsafe" "$volume/data-link/"
    rm -- "$volume/data-link"
    chmod 0750 "$data"
    rebuild_refused "$unsafe" "$data"
    chmod 0700 "$data"
    ln "$data/records.log" "$volume/linked-log"
    rebuild_refused "$unexpected" "$data"
    rm -- "$volume/linked-log"
    : >"$data/unexpected"
    rebuild_refused "$unexpected" "$data"
    rm -- "$data/unexpected"
    rebuild_refused "$unexpected" "$volume/retired-economy"

    # The command is not bound to the project volume, so check placement first.
    assert_on_volume "$data" "$data/records.log" "$data/commit.state" "$data/store.lock"
    before=$(fingerprint "$data/records.log" "$data/commit.state" "$data/store.lock")
    timeout 60 "$binary" rebuild-economy-data "$data"
    after=$(fingerprint "$data/records.log" "$data/commit.state" "$data/store.lock")
    [[ "$before" == "$after" ]] || fail "the rebuild changed the restored files"
    [[ "$(LC_ALL=C ls -A "$data" | tr '\n' ' ')" == \
        "base.emda-cp checkpoint.selection commit.state records.log store.lock " ]] ||
        fail "the rebuild left unexpected files"
    assert_on_volume "$data/base.emda-cp" "$data/checkpoint.selection"
    rebuild_refused "$unexpected" "$data"

    exercise_store restored economy
    lock_volume
    assert_no_plaintext_outside_volume
    open_volume
    mount_volume
    exercise_store reopen economy
}
economy_drill
echo "economy backup, restore, rebuild and reopen passed"

python3 - "$scratch" "$volume" <<'KEYS'
import os
import pathlib
import sys

scratch, volume = map(pathlib.Path, sys.argv[1:])
keys = [(scratch / name).read_bytes()
        for name in ("key", "wrong-key", "archive.key", "wrong-archive.key")]

def unreadable(error):
    raise error

for folder, folders, files in os.walk(volume, onerror=unreadable):
    # mkfs leaves this root-owned; the operator and server cannot write to it.
    if "lost+found" in folders:
        folders.remove("lost+found")
    for name in files:
        content = (pathlib.Path(folder) / name).read_bytes()
        assert not any(key in content for key in keys), f"key material in {folder}/{name}"
KEYS

cleanup
trap - EXIT
printf '%s\n' "LUKS2 project volume verification passed"
