"""Exercise v0.7.0 and current Python and Node SDKs on both server builds."""
import argparse
from contextlib import ExitStack
import hashlib
import importlib.util
import json
from pathlib import Path
import secrets
import subprocess
import tempfile

import upgrade_drill as drill

ROOT = Path(__file__).resolve().parents[1]
BASE = "aad4bbdd7c3c544437975aa98c326b8f0464f9bc"

NODE = """
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
const {module, current, legacy, ca, ...options} = JSON.parse(readFileSync(0, 'utf8'));
const {Client, ServerError} = await import(module);
const c = new Client({...options, ca: readFileSync(ca)});
const key = current ? "new/🐈" : "old/🐈";
const bytes = Buffer.from([0, 255]);
assert.deepEqual(await c.kvGet(key), bytes);
assert.deepEqual((await c.kvKeys(key)).keys, [key]);
assert.equal((await c.documentGet('items', key)).name, key);
assert.deepEqual((await c.sqlRead('SELECT label FROM items WHERE label = ?', [key])).rows, [[key]]);
if (current) {
  const attempt = () => c.kvCompareDelete(key, bytes);
  if (legacy) {
    await assert.rejects(attempt, e => e instanceof ServerError && e.code === 'invalid_request');
    assert.deepEqual(await c.kvGet(key), bytes);
  } else {
    await attempt();
    assert.equal(await c.kvGet(key), null);
  }
}
await c.kvPut(key, Buffer.from('node'));
"""


def check(binary, legacy, root, clients, node):
    root.mkdir(mode=0o700)
    drill.generate_self_signed_tls(root / "tls", [])
    ca = root / "tls/cert.pem"
    tokens = {name: secrets.token_hex(32) for name in ("ordinary", "economy")}
    ordinary = drill.build_project_spec("ordinary", tokens["ordinary"])
    economy = drill.build_project_spec("economy", tokens["economy"], economy_bytes=16 << 20)
    economy.update(economy_sql=True, economy_documents=True)
    data = drill.make_private_dir(root / "data")
    config = drill.write_server_config(root / "config.json", data_root=data, tls_cert=ca,
                                       tls_key=root / "tls/key.pem", projects=[ordinary, economy])
    with ExitStack() as stack:
        _, port = drill.start_server(stack, binary, config, "matrix", [])
        for project, token in tokens.items():
            for current, sdk, module in clients:
                client = drill.make_client(sdk, port=port, project=project, token=token, ca_file=ca)
                key = "new/🐈" if current else "old/🐈"
                with client.open_session() as c:
                    if not current:
                        c.document_create("items", {"fields": []})
                        c.sql("CREATE TABLE items (label TEXT PRIMARY KEY)")
                    c.document_insert("items", key, {"name": key})
                    c.sql("INSERT INTO items VALUES (?)", [key])
                    c.kv_put(key, b"\x00\xff")
                if current:
                    try:
                        client.kv_compare_put(key, b"\x00\xff", b"changed")
                    except sdk.ServerError as error:
                        if not legacy or error.code != "invalid_request":
                            raise
                    else:
                        if legacy or client.kv_get(key) != b"changed":
                            raise RuntimeError("unexpected conditional update")
                        client.kv_compare_put(key, b"changed", b"\x00\xff")
                payload = dict(module=module.as_uri(), current=current, legacy=legacy,
                               host="127.0.0.1", port=port, serverName="localhost", project=project,
                               credential="operator", token=token, ca=str(ca))
                subprocess.run([node, "--input-type=module", "-e", NODE],
                               input=json.dumps(payload), text=True, check=True, timeout=30)
                if client.kv_get(key) != b"node":
                    raise RuntimeError("Node to Python readback failed")
                print("PASS", "released" if legacy else "candidate", project,
                      "current SDKs" if current else "released SDKs")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("released", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--node", default="node")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        clients = []
        for current in (False, True):
            files = []
            for source, suffix in [("sdk/python/emda_db.py", ".py"), ("sdk/node/index.js", ".mjs")]:
                path = root / (("current" if current else "released") + suffix)
                path.write_bytes((ROOT / source).read_bytes() if current else subprocess.check_output(
                    ["git", "show", f"{BASE}:{source}"], cwd=ROOT))
                files.append(path)
            spec = importlib.util.spec_from_file_location(files[0].stem, files[0])
            sdk = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(sdk)
            clients.append((current, sdk, files[1]))
        for legacy, binary in [(True, args.released), (False, args.candidate)]:
            print("SHA-256", hashlib.sha256(binary.read_bytes()).hexdigest())
            check(binary.resolve(), legacy, root / str(legacy), clients, args.node)


if __name__ == "__main__":
    main()
