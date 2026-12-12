#!/usr/bin/env python3
"""Produce or verify synthetic, cross-host backup fixtures. Never points at a live store."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import subprocess
import tempfile

import upgrade_drill as drill


def require(condition, label):
    if not condition:
        raise RuntimeError(label)


def reject(binary, destination, expected_error, *args):
    attempt = subprocess.run([binary, *args], capture_output=True, umask=0o077)
    stderr = attempt.stderr.decode("utf-8", errors="replace")
    require(attempt.returncode == 1,
            f"archive rejection returned {attempt.returncode}, expected 1")
    require(expected_error in stderr,
            f"archive rejection lacked {expected_error!r}: {stderr.strip()}")
    require(not os.path.lexists(destination),
            "damaged or unauthorized archive published a destination")


def projects(binary, root, phase):
    sdk = drill.load_sdk(Path(__file__).resolve().parents[1])
    # The two servers use independent TLS identities and access tokens.
    tokens = {name: secrets.token_hex(32) for name in ("ordinary", "economy")}
    ordinary = drill.build_project_spec("ordinary", tokens["ordinary"],
        store_key_file=root / "store.key" if phase != "create" else None)
    economy = drill.build_project_spec("economy", tokens["economy"], economy_bytes=16 << 20)
    economy.update(economy_sql=True, economy_documents=True)
    config = drill.write_server_config(root / "config.json", data_root=root / "data",
        tls_cert=root / "tls/cert.pem", tls_key=root / "tls/key.pem", projects=[ordinary, economy])
    with ExitStack() as stack:
        _, port = drill.start_server(stack, binary, config, phase, [])
        for name, token in tokens.items():
            client = drill.make_client(sdk, port=port, project=name, token=token, ca_file=root / "tls/cert.pem")
            with client.open_session() as c:
                if phase == "create":
                    c.document_create("items", {"fields": []})
                    c.sql("CREATE TABLE items (id INTEGER PRIMARY KEY, label TEXT UNIQUE)")
                    for i in range(24):
                        c.kv_put(str(i), bytes([0, i, 255]))
                        c.document_insert("items", str(i), {"id": i, "name": name})
                        c.sql("INSERT INTO items VALUES (?, ?)", [i, f"{name}-{i}"])
                    c.kv_delete("1")
                    c.document_delete("items", "2")
                    c.sql("DELETE FROM items WHERE id = 3")
                    c.kv_put("4", name.encode())
                    c.document_replace("items", "5", {"id": 5, "name": "İstanbul"})
                    c.sql("UPDATE items SET label = ? WHERE id = 6", ["İstanbul"])
                for i in range(24):
                    expected = None if i == 1 else name.encode() if i == 4 else bytes([0, i, 255])
                    require(c.kv_get(str(i)) == expected, f"{phase}: {name} KV {i}")
                    doc = None if i == 2 else {"id": i, "name": "İstanbul" if i == 5 else name}
                    require(c.document_get("items", str(i)) == doc, f"{phase}: {name} document {i}")
                rows = [[i, "İstanbul" if i == 6 else f"{name}-{i}"] for i in range(24) if i != 3]
                require(c.sql_read("SELECT id, label FROM items ORDER BY id")["rows"] == rows,
                        f"{phase}: {name} rows")
                if phase == "verify":
                    c.kv_put("after", b"ok")
                    c.document_insert("items", "after", {"ok": True})
                    c.sql("CREATE TABLE restored (id INTEGER PRIMARY KEY)")
                    c.sql("INSERT INTO restored VALUES (7)")
                elif phase == "restart":
                    require(c.kv_get("after") == b"ok", "post-restore KV")
                    require(c.document_get("items", "after") == {"ok": True}, "post-restore document")
                    require(c.sql_read("SELECT id FROM restored")["rows"] == [[7]], "post-restore SQL")
            if phase == "verify" and name == "economy":
                client.request({"op": "economy_reclaim", "grant_bytes": 0})


def execute(opts, root):
    binary = opts.binary.resolve(strict=True)
    archive = opts.archive.absolute()
    key = opts.key.absolute()
    require(not key.is_relative_to(archive), "use a separate key destination")
    data = drill.make_private_dir(root / "data")
    drill.generate_self_signed_tls(root / "tls", [])
    ordinary, economy = archive / "ordinary", archive / "economy.emda"

    def command(*args):
        subprocess.run([binary, *args], check=True, stdout=subprocess.PIPE, umask=0o077)

    refused = []
    portable = ["--new-witness", "v2"] if opts.new_witness else []
    if opts.phase == "create":
        archive.mkdir(mode=0o700)
        drill.write_random_key(key)
        projects(binary, root, "create")
        before = drill.hash_tree(data)
        command("encrypted-project-backup", data / "ordinary", ordinary, key, "67108864", "134217728")
        command("encrypted-backup", data / "economy/data", economy, key)
        require(before == drill.hash_tree(data), "source content changed")
    else:
        before = drill.hash_tree(archive)
        command("encrypted-verify", economy, key, "67108864")
        store_key = drill.write_random_key(root / "store.key")
        # Corrupt private copies, leaving the original archives untouched.
        negative_checks = []
        for name in ("manifest", "data.emda", "sql.emda"):
            damaged_pair = shutil.copytree(ordinary, root / f"bad-{name}")
            member = damaged_pair / name
            contents = bytearray(member.read_bytes())
            contents[len(contents) // 2] ^= 1
            member.write_bytes(contents)
            destination = data / f"refused-{name}"
            expected = "project archive manifest authentication failed" if name == "manifest" else \
                "encrypted backup authentication or cryptography failed"
            negative_checks.append((name, destination, expected,
                ("encrypted-project-restore", damaged_pair, destination, key,
                 "67108864", "201326592", "--store-key-file", store_key)))
        damaged_data = shutil.copyfile(economy, root / "bad-economy.emda")
        contents = bytearray(damaged_data.read_bytes())
        contents[len(contents) // 2] ^= 1
        damaged_data.write_bytes(contents)
        destination = data / "refused-economy.emda"
        negative_checks.append(("economy.emda", destination,
            "encrypted backup authentication or cryptography failed",
            ("encrypted-restore", damaged_data, destination, key, *portable)))
        wrong_key = drill.write_random_key(root / "wrong.key")
        destination = data / "refused-wrong-project-key"
        negative_checks.append(("wrong project key", destination,
            "project archive manifest authentication failed",
            ("encrypted-project-restore", ordinary, destination, wrong_key,
             "67108864", "201326592", "--store-key-file", store_key)))
        destination = data / "refused-wrong-economy-key"
        negative_checks.append(("wrong economy key", destination,
            "encrypted backup authentication or cryptography failed",
            ("encrypted-restore", economy, destination, wrong_key, *portable)))
        for label, destination, expected, args in negative_checks:
            reject(binary, destination, expected, *args)
            refused.append(label)
        command("encrypted-project-restore", ordinary, data / "ordinary", key, "67108864",
                "201326592", "--store-key-file", store_key)
        (data / "economy").mkdir(mode=0o700)
        command("encrypted-restore", economy, data / "economy/data", key, *portable)
        command("rebuild-economy-data", data / "economy/data")
        projects(binary, root, "verify")
        projects(binary, root, "restart")
        require(before == drill.hash_tree(archive), "archive content changed")
    return dict(phase=opts.phase, new_witness=opts.new_witness, system=platform.system(), arch=platform.machine(),
                server=hashlib.sha256(binary.read_bytes()).hexdigest(),
                archives=drill.hash_tree(archive), refused=len(refused), status="pass")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["create", "verify"])
    parser.add_argument("binary", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("key", type=Path)
    parser.add_argument("--new-witness", choices=["v2"])
    args = parser.parse_args()
    if args.phase == "create" and args.new_witness:
        parser.error("--new-witness requires verify")
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as folder:
        print(json.dumps(execute(args, Path(folder)), sort_keys=True))
