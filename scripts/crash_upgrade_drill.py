"""Recover a killed released writer's stopped copy with a candidate server.

Uses private throwaway storage and loopback TLS. The last write is sent
without reading its reply. Its server-side execution point is unknown.
This is a process crash exercise, not a power loss simulation.
"""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile

import upgrade_drill as drill

SDK = drill.load_sdk(Path(__file__).resolve().parents[1])
BEFORE = b"acknowledged"
AFTER = bytes(range(256)) * 256


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def manifest(root):
    files = drill.hash_tree(root)
    attrs = {}
    if sys.platform.startswith("linux"):
        # copytree's copy2 may silently skip unsupported extended attributes.
        for path in [root, *root.rglob("*")]:
            names = os.listxattr(path)
            if path.name == "records.log":
                with path.open("rb") as source:
                    if source.read(8) == b"EMDALOG3":
                        require("user.db.commit.v3" in names, "missing V3 metadata witness")
            if names:
                attrs[path.relative_to(root).as_posix()] = {
                    name: hashlib.sha256(os.getxattr(path, name)).hexdigest() for name in names}
    return dict(files=files, xattrs=attrs)


def preserve(active):
    # Managed economy selections can reference an absolute checkpoint path.
    # Move the stopped tree aside and put only the clone at its former path.
    original = active.rename(active.with_name("preserved"))
    baseline = manifest(original)
    shutil.copytree(original, active)
    require(manifest(active) == baseline, "crash copy differs from original")
    return original, baseline


def seed(session):
    session.kv_put("keep", b"first")
    session.kv_put("keep", BEFORE)
    session.kv_put("gone", BEFORE)
    session.kv_delete("gone")
    session.document_create("items", {"fields": []})
    session.document_insert("items", "1", {"label": "first"})
    session.document_replace("items", "1", {"label": "kept"})
    session.document_insert("items", "2", {"label": "gone"})
    require(session.document_delete("items", "2") is True, "document deletion failed")
    session.sql("CREATE TABLE items (id INTEGER PRIMARY KEY, label TEXT)")
    session.sql("INSERT INTO items VALUES (1, 'first')")
    session.sql("UPDATE items SET label = 'kept' WHERE id = 1")
    session.sql("INSERT INTO items VALUES (2, 'gone')")
    session.sql("DELETE FROM items WHERE id = 2")
    session.kv_put("last", BEFORE)


def verify(session, *, candidate_write=False):
    require(session.kv_get("keep") == BEFORE and session.kv_get("gone") is None,
            "acknowledged KV state changed")
    require(session.document_get("items", "1") == {"label": "kept"}
            and session.document_get("items", "2") is None, "document state changed")
    require(session.sql_read("SELECT id, label FROM items")["rows"] == [[1, "kept"]],
            "SQL state changed")
    require(session.kv_get("candidate") == (b"written" if candidate_write else None),
            "unexpected candidate write state")
    last = session.kv_get("last")
    require(last in (BEFORE, AFTER), "missing or torn last value")
    return "before" if last == BEFORE else "after"


def crash_writer(binary, config, connect):
    with subprocess.Popen([binary, config], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          umask=0o077, text=True) as process:
        try:
            client = connect(drill.wait_ready_port(process))
            with client.open_session() as session:
                seed(session)
                require(verify(session) == "before", "incorrect seed")
                # Use the already authenticated session. Do not wait for or
                # interpret a response, and never replay this request.
                frame = client._encode_request(
                    dict(op="kv_put", key="last", value_hex=AFTER.hex()), None)
                session._stream.settimeout(5)
                session._stream.sendall(frame)
                process.kill()
                require(process.wait(timeout=10) == -signal.SIGKILL, "writer did not die by SIGKILL")
                return len(frame)
        finally:
            if process.poll() is None:
                process.kill()


def exercise(root, profile, released, candidate, cert, key):
    active = drill.make_private_dir(root / "active")
    economy = profile == "economy"
    token = secrets.token_hex(32)
    spec = drill.build_project_spec(profile, token)
    if economy:
        spec.update(economy_data_bytes=16 << 20, economy_documents=True, economy_sql=True)
    config = drill.write_server_config(root / "config.json", data_root=active,
                                       tls_cert=cert, tls_key=key, projects=[spec])

    def connect(port):
        return drill.make_client(SDK, port=port, project=profile, token=token, ca_file=cert)

    sent = crash_writer(released, config, connect)
    original, baseline = preserve(active)
    observations = {}
    phases = ["recovery", "restart"]
    if economy:
        phases.append("restart_after_reclaim")
    for phase in phases:
        with ExitStack() as stack:
            _, port = drill.start_server(stack, candidate, config, phase, [])
            client = connect(port)
            with client.open_session() as session:
                observations[phase] = verify(session, candidate_write=phase != "recovery")
                if phase == "recovery":
                    session.kv_compare_put("candidate", None, b"written")
                elif phase == "restart" and economy:
                    session.request({"op": "economy_reclaim", "grant_bytes": 0})
                    observations["after_reclaim"] = verify(session, candidate_write=True)
        require(len(set(observations.values())) == 1, "last value changed after recovery")
        require(manifest(original) == baseline, "preserved crash generation changed")
    return dict(project=profile, signal="SIGKILL", last_frame_bytes_sent=sent,
                last_value=observations, preserved_files=len(baseline["files"]),
                linux_xattrs_checked=sum(map(len, baseline["xattrs"].values())),
                preserved_unchanged=True)


def run(released, candidate):
    def digest(binary):
        with binary.open("rb") as source:
            hasher = hashlib.sha256()
            for block in iter(lambda: source.read(1 << 20), b""):
                hasher.update(block)
            return hasher.hexdigest()

    old, new = digest(released), digest(candidate)
    require(old != new, "expected distinct released and candidate binaries")
    with tempfile.TemporaryDirectory(prefix="emda-crash-upgrade-") as tmp:
        root = Path(tmp).resolve()
        cert, key = drill.generate_self_signed_tls(root / "tls", [])
        results = [exercise(root / profile, profile, released, candidate, cert, key)
                   for profile in ("ordinary", "economy")]
    return dict(released_sha256=old, candidate_sha256=new, results=results,
                scope="SIGKILL after TLS sendall, reply unread, server execution point unknown")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("released", type=Path, help="trusted released emda-server")
    parser.add_argument("candidate", type=Path, help="trusted candidate emda-server")
    args = parser.parse_args()
    print(json.dumps(run(args.released.resolve(strict=True), args.candidate.resolve(strict=True)), indent=2))
