"""Exercise Python, Node and optional Rust clients across worker and ingress versions."""
import argparse
from contextlib import ExitStack
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import socketserver
import sys
import threading
import subprocess
import tempfile

import upgrade_drill as drill

ROOT = Path(__file__).resolve().parents[1]
BASES = {
    "0.7.0": "aad4bbdd7c3c544437975aa98c326b8f0464f9bc",
    "0.8.0": "09d5af8ed21d9321fe5eb7a0a1f674ba11cda18b",
    "0.9.0": "refs/tags/v0.9.0^{commit}",
}

NODE = """
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
const {module, current, legacy, conditional, batch, ca, ...options} = JSON.parse(readFileSync(0, 'utf8'));
const {Client, ServerError, ConnectError} = await import(module);
const c = new Client({...options, ca: readFileSync(ca)});
const key = current ? "new/🐈" : "old/🐈";
const bytes = Buffer.from([0, 255]);
assert.deepEqual(await c.kvGet(key), bytes);
assert.deepEqual((await c.kvKeys(key)).keys, [key]);
assert.equal((await c.documentGet('items', key)).name, key);
assert.deepEqual((await c.sqlRead('SELECT label FROM items WHERE label = ?', [key])).rows, [[key]]);
if (current) {
  const session = await c.openSession();
  const attempt = () => session.kvGetMany([key, 'missing', 'empty', key]);
  if (batch) {
    assert.deepEqual(await attempt(), [bytes, null, Buffer.alloc(0), bytes]);
    assert.deepEqual(await session.kvGet(key), bytes);
  } else {
    await assert.rejects(attempt, e => e instanceof ServerError && e.code === 'invalid_request');
    await assert.rejects(session.kvGet(key), ConnectError);
    assert.deepEqual(await c.kvGet(key), bytes);
  }
  session.close();
  const writer = await c.openSession();
  const put = () => writer.kvPutMany([['node/existing', bytes], ['node/new', Buffer.alloc(0)]]);
  if (batch) {
    assert.equal(await put(), null);
    assert.deepEqual(await writer.kvGetMany(['node/existing', 'node/new']), [bytes, Buffer.alloc(0)]);
  } else {
    await assert.rejects(put, e => e instanceof ServerError && e.code === 'invalid_request');
    await assert.rejects(writer.kvGet(key), ConnectError);
  }
  writer.close();
}
if (conditional) {
  const session = await c.openSession();
  const attempt = () => session.kvCompareDelete(key, bytes);
  if (legacy) {
    await assert.rejects(attempt, e => e instanceof ServerError && e.code === 'invalid_request');
    await assert.rejects(session.kvGet(key), ConnectError);
    assert.deepEqual(await c.kvGet(key), bytes);
  } else {
    await attempt();
    assert.equal(await session.kvGet(key), null);
  }
  session.close();
}
await c.kvPut(key, Buffer.from('node'));
"""


def start_ingress(stack, binary, root, worker_port, ca, projects, *,
                  worker_name="localhost", ingress_identity=None, on_connect=None, worker_crl=None):
    routes = start_routes(stack, root, worker_port, ca, projects, worker_name=worker_name,
                          on_connect=on_connect, worker_crl=worker_crl)
    cert, key = ingress_identity or (ca, root / "tls/key.pem")
    return launch_ingress(stack, binary, root, cert, projects, routes, tls_key=key)


def start_routes(stack, root, worker_port, ca, projects, *,
                 worker_name="localhost", on_connect=None, worker_crl=None):
    # Use the Harbor relay against a fixed worker. No control plane or systemd.
    sys.path.insert(0, str(ROOT / "deploy/harbor"))
    try:
        from route import relay
    finally:
        sys.path.pop(0)

    class Tunnel(socketserver.BaseRequestHandler):
        def handle(self):
            with socket.create_connection(("127.0.0.1", worker_port), timeout=5) as upstream:
                # Match deploy/harbor/route.py Route.connect for short TLS records.
                upstream.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                if on_connect is not None:
                    on_connect()
                relay(self.request, upstream, 10)

    routes = []
    for project in projects:
        path = root / project["id"]
        proxy = stack.enter_context(socketserver.UnixStreamServer(str(path), Tunnel))
        thread = threading.Thread(target=proxy.serve_forever, args=(0.05,))
        thread.start()
        stack.callback(thread.join)
        stack.callback(proxy.shutdown)
        routes.append(dict(id=project["id"], socket=str(path), server_name=worker_name, ca_file=str(ca)))
        if worker_crl is not None:
            routes[-1]["worker_crl"] = str(worker_crl)
    return routes


def launch_ingress(stack, binary, root, ca, projects, routes, *, tls_key=None, groups=None, max_connections=16):
    return launch_ingress_process(stack, binary, root, ca, projects, routes,
                                  tls_key=tls_key, groups=groups, max_connections=max_connections)[1]


def launch_ingress_process(stack, binary, root, ca, projects, routes, *, tls_key=None, groups=None,
                           max_connections=16):
    credentials = root / "credentials"
    credentials.write_text(json.dumps(dict(projects=[
        dict(id=p["id"], credentials=p["credentials"]) for p in projects])))
    credentials.chmod(0o600)
    config = root / "ingress.json"
    settings = dict(bind="127.0.0.1:0", tls_cert=str(ca),
        tls_key=str(tls_key or root / "tls/key.pem"), max_connections=max_connections, timeout_ms=5000,
        credentials_file=str(credentials), credentials_poll_ms=1000, projects=routes)
    if groups is not None:
        settings["kv_groups"] = groups
    config.write_text(json.dumps(settings))
    proc = subprocess.Popen([binary, "harbor-ingress", config], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, umask=0o077)
    stack.callback(drill.stop_server, proc, "ingress")
    return proc, drill.wait_ready_port(proc)


def check_batch(client, sdk, key, supported):
    with client.open_session() as session:
        session.kv_put("empty", b"")
        try:
            values = session.kv_get_many([key, "missing", "empty", key])
        except sdk.ServerError as error:
            if supported or error.code != "invalid_request":
                raise
            try:
                session.kv_get(key)
            except sdk.ConnectError:
                pass
            else:
                raise RuntimeError("reused rejected batch session")
        else:
            if not supported or values != [b"\x00\xff", None, b"", b"\x00\xff"]:
                raise RuntimeError("unexpected batch response")
            if session.kv_get(key) != b"\x00\xff":
                raise RuntimeError("batch session readback failed")
    if client.kv_get(key) != b"\x00\xff":
        raise RuntimeError("fresh connection readback failed")


def check_atomic_put(client, sdk, supported):
    with client.open_session() as session:
        try:
            result = session.kv_put_many([("python/existing", bytes([0, 255])), ("python/new", b"")])
        except sdk.ServerError as error:
            if supported or error.code != "invalid_request":
                raise
            try:
                session.kv_get("python/existing")
            except sdk.ConnectError:
                return
            raise RuntimeError("reused rejected atomic write session")
        if not supported or result is not None:
            raise RuntimeError("unexpected atomic write acknowledgment")
        if session.kv_get_many(["python/existing", "python/new"]) != [bytes([0, 255]), b""]:
            raise RuntimeError("atomic write session readback failed")


def check_put_state(client, languages, supported):
    # Single-key reads work even on old components. Check both sides of
    # each attempted overwrite + insert independently on a fresh connection.
    expected = (bytes([0, 255]), b"") if supported else (b"before", None)
    with client.open_session() as session:
        for language in languages:
            actual = (session.kv_get(language + "/existing"), session.kv_get(language + "/new"))
            if actual != expected:
                raise RuntimeError(f"{language} atomic write state mismatch")


def check(binary, legacy, root, clients, node, ingress=None, *, released_conditional, batch, rust_client):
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
        if ingress:
            port = start_ingress(stack, ingress, root, port, ca, [ordinary, economy])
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
                    conditional = current or released_conditional
                    if conditional:
                        try:
                            c.kv_compare_put(key, b"\x00\xff", b"changed")
                        except sdk.ServerError as error:
                            if not legacy or error.code != "invalid_request":
                                raise
                            try:
                                c.kv_get(key)
                            except sdk.ConnectError:
                                pass
                            else:
                                raise RuntimeError("reused rejected protocol session")
                        else:
                            if legacy or c.kv_get(key) != b"changed":
                                raise RuntimeError("unexpected conditional update")
                            c.kv_compare_put(key, b"changed", b"\x00\xff")
                payload = dict(module=module.as_uri(), current=current, legacy=legacy, conditional=conditional, batch=batch,
                               host="127.0.0.1", port=port, serverName="localhost", project=project,
                               credential="operator", token=token, ca=str(ca))
                if current:
                    check_batch(client, sdk, key, batch)
                    languages = ["python", "node"] + (["rust"] if rust_client else [])
                    for language in languages:
                        client.kv_put(language + "/existing", b"before")
                    check_put_state(client, languages, False)
                    check_atomic_put(client, sdk, batch)
                    if rust_client:
                        probe = subprocess.run([rust_client], input=json.dumps(payload), text=True,
                                               stdout=subprocess.PIPE, check=True, timeout=20)
                        expected = "atomic put accepted" if batch else "atomic put rejected"
                        if probe.stdout.strip() != expected:
                            raise RuntimeError("missing Rust atomic write receipt")
                subprocess.run([node, "--input-type=module", "-e", NODE],
                               input=json.dumps(payload), text=True, check=True, timeout=30)
                if client.kv_get(key) != b"node":
                    raise RuntimeError("Node to Python readback failed")
                if current:
                    check_put_state(client, languages, batch)
                    print("PASS", project, "atomic put", "applied" if batch else "unchanged",
                          "Python + Node + Rust" if rust_client else "Python + Node")
                    print("PASS", project, "batch", "supported" if batch else "rejected",
                          "Python + Node + Rust" if rust_client else "Python + Node")
                print("PASS", project,
                      "current SDKs" if current else "released SDKs")


def generation_manifest(data):
    manifest = drill.hash_tree(data)
    for path in data.rglob("records.log"):
        with path.open("rb") as source:
            magic = source.read(8)
        if magic == b"EMDALOG3":
            witness = os.getxattr(path, "user.db.commit.v3")
            manifest[path.relative_to(data).as_posix()]["witness"] = hashlib.sha256(witness).hexdigest()
    return manifest


def check_generation(data, expected):
    if generation_manifest(data) != expected:
        raise RuntimeError("generation files or metadata witnesses changed")


def check_historical_fold(root, candidate):
    """A v0.9 fold covered an injected error in an obsolete record."""
    fixture = ROOT / "tests" / "fixtures" / "fold-damage-v09"
    data = drill.make_private_dir(root / "historical")
    (data / "store.lock").touch()
    for name in ("records.log", "commit.state"):
        shutil.copyfile(fixture / name, data / name)
    baseline = generation_manifest(data)
    info = baseline["records.log"]
    # Even supplying the SHA of the damaged file must not bypass record checks.
    result = subprocess.run([
        candidate, "verify-plain-log", data, str(info["size"]), info["sha256"],
    ], capture_output=True, timeout=30)
    if (result.returncode != 1 or result.stdout
            or b"record checksum mismatch" not in result.stderr):
        raise RuntimeError(f"historical damage was not correctly refused: {result!r}")
    check_generation(data, baseline)
    print("PASS historical fold checksum refusal", flush=True)


def check_storage(root, released, candidate, old, new):
    """Use only disposable, stopped copies for the previous reader."""
    root.mkdir(mode=0o700)
    check_historical_fold(root, candidate)
    cert, key = drill.generate_self_signed_tls(root / "tls", [])
    tokens = {name: secrets.token_hex(32) for name in ("ordinary", "economy")}
    ordinary = drill.build_project_spec("ordinary", tokens["ordinary"])
    economy = drill.build_project_spec("economy", tokens["economy"], economy_bytes=16 << 20)
    economy.update(economy_sql=True, economy_documents=True)

    def verify(session, version):
        expected = (version.encode(), {"label": version}, [[version]])
        actual = (session.kv_get("items"), session.document_get("items", "1"),
                  session.sql_read("SELECT label FROM items WHERE id = 1")["rows"])
        if actual != expected:
            raise RuntimeError(f"generation mismatch: {actual!r} != {expected!r}")
        pair = (session.kv_get("batch/existing"), session.kv_get("batch/new"))
        expected_pair = (b"before", None) if version == "before" else (bytes([0, 255]), b"")
        if pair != expected_pair:
            raise RuntimeError(f"atomic batch mismatch in {version} generation")

    def exercise(data, phase, binary, sdk):
        config = drill.write_server_config(root / "config.json", data_root=data,
            tls_cert=cert, tls_key=key, projects=[ordinary, economy])
        with ExitStack() as stack:
            _, port = drill.start_server(stack, binary, config, phase, [])
            for project, token in tokens.items():
                client = drill.make_client(sdk, port=port, project=project, token=token, ca_file=cert)
                with client.open_session() as session:
                    if phase == "seed":
                        session.kv_put("items", b"before")
                        session.kv_put("batch/existing", b"before")
                        session.document_create("items", {"fields": []})
                        session.document_insert("items", "1", {"label": "before"})
                        session.sql("CREATE TABLE items (id INTEGER PRIMARY KEY, label TEXT)")
                        session.sql("INSERT INTO items VALUES (1, 'before')")
                    if phase in ("seed", "upgrade", "rollback"):
                        verify(session, "before")
                    if phase == "upgrade":
                        session.kv_compare_put("items", b"before", b"after")
                        session.kv_put_many([("batch/existing", bytes([0, 255])), ("batch/new", b"")])
                        session.document_replace("items", "1", {"label": "after"})
                        session.sql("UPDATE items SET label = 'after' WHERE id = 1")
                    if phase == "reclaim" and project == "economy":
                        session.request({"op": "economy_reclaim", "grant_bytes": 0})
                if phase not in ("seed", "rollback"):
                    with client.open_session() as session:
                        verify(session, "after")
        # Inspect each stopped log with the candidate, even after an old reader.
        baseline = generation_manifest(data)
        logs = [name for name in baseline if Path(name).name == "records.log"]
        if len(logs) != 3:
            raise RuntimeError(f"expected ordinary data + SQL and economy data, got {logs}")
        for name in logs:
            info = baseline[name]
            output = subprocess.check_output([
                candidate, "verify-plain-log", (data / name).parent,
                str(info["size"]), info["sha256"],
            ], timeout=30)
            report = json.loads(output)
            if (report["log_bytes"] != info["size"] or report["sha256"] != info["sha256"]
                    or report["expected_sha256_checked"] is not True or report["operations"] <= 0):
                raise RuntimeError(f"log verification failed for {phase} {name}")
        check_generation(data, baseline)
        print("PASS storage", phase, flush=True)

    # Managed selections contain absolute paths. Only one generation can
    # occupy that path at a time. A clone opened elsewhere could silently
    # read the preserved generation's checkpoint instead of its own.
    active = drill.make_private_dir(root / "active")
    exercise(active, "seed", released, old)
    original = active.rename(root / "original")
    baseline = generation_manifest(original)
    shutil.copytree(original, active)
    check_generation(active, baseline)
    for phase in ("upgrade", "reclaim"):
        exercise(active, phase, candidate, new)
        preserved = active.rename(root / (phase + "-preserved"))
        snapshot = generation_manifest(preserved)
        shutil.copytree(preserved, active)
        check_generation(active, snapshot)
        exercise(active, "old-reader-" + phase, released, old)
        active.rename(root / (phase + "-read"))
        check_generation(preserved, snapshot)
        preserved.rename(active)
    active.rename(root / "candidate")
    shutil.copytree(original, active)
    check_generation(active, baseline)
    exercise(active, "rollback", released, old)
    check_generation(original, baseline)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("released", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--node", default="node")
    parser.add_argument("--rust-client", type=Path, help="path to the kv_upgrade_client example")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--released-version", choices=BASES,
                      help="SDK baseline matching the released binary (default 0.7.0)")
    mode.add_argument("--storage-only", type=Path, metavar="RELEASED_PYTHON_SDK",
                        help="run just storage phases using a trusted, local old emda_db.py")
    args = parser.parse_args()
    if args.storage_only and args.rust_client:
        parser.error("--rust-client requires the SDK matrix")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        if args.storage_only:
            spec = importlib.util.spec_from_file_location("previous_sdk", args.storage_only)
            old = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(old)
            check_storage(root / "storage", args.released.resolve(), args.candidate.resolve(),
                          old, drill.load_sdk(ROOT))
            return
        version = args.released_version or "0.7.0"
        base = BASES[version]
        released_conditional = version != "0.7.0"
        if subprocess.check_output([args.released.resolve(), "--version"], text=True).strip() != f"emda-server {version}":
            parser.error(f"expected a released {version} server")
        clients = []
        for current in (False, True):
            files = []
            for source, suffix in [("sdk/python/emda_db.py", ".py"), ("sdk/node/index.js", ".mjs")]:
                path = root / (("current" if current else "released") + suffix)
                path.write_bytes((ROOT / source).read_bytes() if current else subprocess.check_output(
                    ["git", "show", f"{base}:{source}"], cwd=ROOT))
                files.append(path)
            spec = importlib.util.spec_from_file_location(files[0].stem, files[0])
            sdk = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(sdk)
            clients.append((current, sdk, files[1]))
        for legacy, binary in [(True, args.released), (False, args.candidate)]:
            print("SHA-256", hashlib.sha256(binary.read_bytes()).hexdigest())
            for label, ingress in [("direct", None), ("old-ingress", args.released),
                                   ("new-ingress", args.candidate)]:
                print("Worker", "released" if legacy else "candidate", label, flush=True)
                reject_conditional = not released_conditional and (legacy or label == "old-ingress")
                check(binary.resolve(), reject_conditional, root / (str(legacy) + label),
                      clients, args.node, ingress.resolve() if ingress else None,
                      released_conditional=released_conditional,
                      batch=not legacy and label != "old-ingress",
                      rust_client=args.rust_client.resolve() if args.rust_client else None)
        check_storage(root / "storage", args.released.resolve(), args.candidate.resolve(),
                      clients[0][1], clients[1][1])


if __name__ == "__main__":
    main()
