#!/usr/bin/env python3
"""Repeatable local 0.5.0 -> candidate upgrade, compatibility, and restore drill.

Stages released base (default: v0.5.0) and candidate (default: HEAD) sources via
`git archive` into a temporary directory (no git worktree, no git writes, no
reads of mutable working-tree server files during compilation), compiles both
`emda-server` binaries into separate temporary Cargo target directories with
`CARGO_INCREMENTAL=0`, `CARGO_PROFILE_DEV_DEBUG=0`, and `cargo --locked -j2`,
and exercises real isolated throwaway stores over hybrid TLS:

- Ordinary project: KV (across <=15B / 16..22B / >22B key boundaries, binary
  values, overwrites, deletes), Documents (schema enforcement, insert, replace,
  delete), and SQL (DDL, parameterized DML, 64-bit bounds, UTF-8, sql_read).
- Economy KV project: `prepare-economy-data`, KV across key boundaries,
  KV-only enforcement, `economy_reclaim`, direct `0.5.0 -> candidate` reopen,
  and single-store encrypted backup/verify/restore plus explicit verification
  of economy backup/restore boundaries.
- Copy backup/restore via supported `emda-server` CLI interfaces
  (`encrypted-project-backup`, `encrypted-project-restore`, `encrypted-backup`,
  `encrypted-verify`, `encrypted-restore`), proving originals and archives are
  preserved byte-for-byte.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import dataclasses
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import selectors
import shlex
import shutil
import signal
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
from typing import Any


REQUIRED_TLS_GROUP = "X25519MLKEM768"
REQUIRED_TLS_CIPHER = "TLS_AES_256_GCM_SHA384"
DEFAULT_BASE_REF = "v0.5.0"
DEFAULT_CANDIDATE_REF = "HEAD"
PROJECT_ARCHIVE_MAX_BYTES = 67_108_864
PROJECT_BACKUP_MAX_SCAN = 134_217_728
PROJECT_RESTORE_MAX_SCAN = 201_326_592
ECONOMY_QUOTA_BYTES = 4 * 1024 * 1024
TOKEN_ORDINARY = "11" * 32
TOKEN_ECONOMY = "22" * 32
EXPIRES_FAR_FUTURE = 4_102_444_800  # 2100-01-01T00:00:00Z

DOCUMENT_SCHEMA = {
    "fields": [
        {
            "path": ["title"],
            "field_type": "String",
            "required": True,
            "nullable": False,
        },
        {
            "path": ["count"],
            "field_type": "Integer",
            "required": True,
            "nullable": False,
        },
    ]
}

# Keys specifically chosen to span <=15B (Short), 16..=22B (Inline added after
# v0.5.0 in live_key.rs), and >22B (Heap) boundaries.
V050_KV_EXPECTED: dict[str, bytes] = {
    "k-short": b"short-v050",  # 7 bytes (Short)
    "k-inline-16bytes": b"inline16-v050",  # 16 bytes (Inline)
    "k-inline-exact-22bytes": b"\x00\x01\xfe\xff-22b-v050",  # 22 bytes (Inline max)
    "k-heap-boundary-23bytes": b"heap23-v050",  # 23 bytes (Heap min)
    "k-heap-long-key-beyond-22-bytes": b"heap-long-v050",  # 31 bytes (Heap)
    "k-overwrite": b"after-v050",  # overwritten value
}
V050_KV_DELETED = ("k-tombstone",)

V050_ECONOMY_POST_RECLAIM_KEY = "k-post-reclaim-18b"  # 18 bytes (Inline)
V050_ECONOMY_POST_RECLAIM_VAL = b"after-reclaim-v050"

CANDIDATE_KV_ADDITIONS: dict[str, bytes] = {
    "cand-short": b"cand-short-val",  # 10 bytes
    "cand-inline-19bytes": b"cand-inline-19-val",  # 19 bytes (Inline)
    "cand-heap-key-more-than-22-bytes": b"cand-heap-val",  # 32 bytes (Heap)
}


@dataclasses.dataclass
class CommandRecord:
    step: str
    command: list[str]
    env_overrides: dict[str, str]
    returncode: int
    duration_seconds: float
    stdout: str
    stderr: str

    def to_dict(self, scratch_root: Path | None = None) -> dict[str, Any]:
        return {
            "step": self.step,
            "command": [
                _redact_scratch(arg, scratch_root) for arg in self.command
            ],
            "command_shell": shlex.join(
                _redact_scratch(arg, scratch_root) for arg in self.command
            ),
            "env_overrides": {
                key: _redact_scratch(value, scratch_root)
                for key, value in self.env_overrides.items()
            },
            "returncode": self.returncode,
            "duration_seconds": round(self.duration_seconds, 3),
            "stdout": _redact_scratch(self.stdout.strip(), scratch_root),
            "stderr": _redact_scratch(self.stderr.strip(), scratch_root),
        }


def _redact_scratch(text: str, scratch_root: Path | None) -> str:
    if scratch_root is None:
        return text
    return text.replace(str(scratch_root), "<SCRATCH>")


def check_hybrid_tls_support() -> tuple[bool, str]:
    """Return whether this Python's SSL library supports EMDA-DB's hybrid TLS."""
    version = getattr(ssl, "OPENSSL_VERSION", "unknown")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if not hasattr(ctx, "set_groups"):
        return (
            False,
            f"Python SSL ({version}) lacks SSLContext.set_groups; "
            f"{REQUIRED_TLS_GROUP} requires OpenSSL 3.5+ "
            f"(on macOS, try /opt/homebrew/bin/python3).",
        )
    try:
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.maximum_version = ssl.TLSVersion.TLSv1_3
        ctx.set_groups(REQUIRED_TLS_GROUP)
        ctx.set_ciphersuites(REQUIRED_TLS_CIPHER)
    except (ssl.SSLError, ValueError, OSError) as exc:
        return (
            False,
            f"Python SSL ({version}) could not configure "
            f"{REQUIRED_TLS_GROUP}/{REQUIRED_TLS_CIPHER}: {exc}",
        )
    return True, version


def run_recorded(
    recorder: list[CommandRecord],
    step: str,
    command: list[str],
    *,
    cwd: Path | None = None,
    env_overrides: dict[str, str] | None = None,
    check: bool = True,
    timeout: float | None = None,
    umask: int | None = None,
) -> CommandRecord:
    """Run a subprocess, capture output and timing, and record the exact call."""
    env = os.environ.copy()
    overrides = dict(env_overrides or {})
    env.update(overrides)
    start = time.monotonic()
    kwargs: dict[str, Any] = {
        "cwd": str(cwd) if cwd is not None else None,
        "env": env,
        "capture_output": True,
        "text": True,
        "timeout": timeout,
    }
    if umask is not None:
        kwargs["umask"] = umask
    completed = subprocess.run(command, **kwargs)
    elapsed = time.monotonic() - start
    record = CommandRecord(
        step=step,
        command=list(command),
        env_overrides=overrides,
        returncode=completed.returncode,
        duration_seconds=elapsed,
        stdout=completed.stdout,
        stderr=completed.stderr,
    )
    recorder.append(record)
    if check and completed.returncode != 0:
        raise RuntimeError(
            f"Step '{step}' failed (rc={completed.returncode}): "
            f"{shlex.join(command)}\nstdout: {completed.stdout}\nstderr: {completed.stderr}"
        )
    return record


def resolve_git_commit(repo_root: Path, ref: str, recorder: list[CommandRecord]) -> str:
    rec = run_recorded(
        recorder,
        f"resolve-ref:{ref}",
        ["git", "-C", str(repo_root), "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"],
    )
    return rec.stdout.strip()


def read_git_status_short(repo_root: Path, recorder: list[CommandRecord]) -> list[str]:
    rec = run_recorded(
        recorder,
        "git-status-short",
        ["git", "-C", str(repo_root), "status", "--short"],
    )
    return [line for line in rec.stdout.splitlines() if line.strip()]


def stage_git_archive(
    repo_root: Path,
    ref: str,
    destination: Path,
    recorder: list[CommandRecord],
) -> None:
    """Stage an immutable snapshot of `ref` via `git archive` (no git worktree)."""
    destination.mkdir(parents=True, exist_ok=True)
    # Avoid materializing historical benchmark data in memory or on disk.
    command = [
        "git", "-C", str(repo_root), "archive", "--format=tar", ref, "--",
        "Cargo.toml", "Cargo.lock", "src", "examples", "sdk/python", "tests/fixtures",
    ]
    start = time.monotonic()
    completed = subprocess.run(command, capture_output=True)
    elapsed = time.monotonic() - start
    recorder.append(
        CommandRecord(
            step=f"stage-archive:{ref}",
            command=command + ["|", "tar", "-xf", "-", "-C", str(destination)],
            env_overrides={},
            returncode=completed.returncode,
            duration_seconds=elapsed,
            stdout=f"archived {len(completed.stdout)} tar bytes",
            stderr=completed.stderr.decode("utf-8", errors="replace"),
        )
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"git archive failed for {ref}: "
            f"{completed.stderr.decode('utf-8', errors='replace')}"
        )
    with tarfile.open(fileobj=io.BytesIO(completed.stdout), mode="r:") as archive:
        _safe_extract_tar(archive, destination)


def _safe_extract_tar(archive: tarfile.TarFile, destination: Path) -> None:
    """Extract tar members safely without allowing path traversal."""
    dest_resolved = destination.resolve()
    for member in archive.getmembers():
        if not (member.isdir() or member.isreg()):
            raise ValueError(f"Unsafe tar member type: {member.name!r}")
        target = (destination / member.name).resolve()
        if target != dest_resolved and dest_resolved not in target.parents:
            raise ValueError(f"Unsafe tar member path: {member.name!r}")
    if sys.version_info >= (3, 12):
        archive.extractall(destination, filter="data")
    else:
        archive.extractall(destination)


def build_emda_server(
    source_dir: Path,
    target_dir: Path,
    label: str,
    recorder: list[CommandRecord],
) -> Path:
    """Compile `emda-server` using isolated temporary target and locked flags."""
    env_overrides = {
        "CARGO_TARGET_DIR": str(target_dir),
        "CARGO_INCREMENTAL": "0",
        "CARGO_PROFILE_DEV_DEBUG": "0",
    }
    run_recorded(
        recorder,
        f"build:{label}",
        [
            "cargo",
            "build",
            "--locked",
            "--features",
            "server",
            "--bin",
            "emda-server",
            "-j2",
        ],
        cwd=source_dir,
        env_overrides=env_overrides,
    )
    binary = target_dir / "debug" / "emda-server"
    if not binary.is_file():
        raise RuntimeError(f"Expected built binary missing at {binary}")
    run_recorded(recorder, f"version:{label}", [str(binary), "--version"])
    return binary


def hash_tree(root: Path) -> dict[str, dict[str, Any]]:
    """Return a deterministic SHA-256 + byte-size manifest of all files under `root`."""
    if not root.exists():
        raise FileNotFoundError(f"Cannot hash missing path: {root}")
    manifest: dict[str, dict[str, Any]] = {}
    if root.is_file():
        digest = hashlib.sha256(root.read_bytes()).hexdigest()
        manifest[root.name] = {"size": root.stat().st_size, "sha256": digest}
        return manifest
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            raise ValueError(f"Unexpected symlink in store/archive tree: {path}")
        if path.is_file():
            h = hashlib.sha256()
            with path.open("rb") as handle:
                while chunk := handle.read(65536):
                    h.update(chunk)
            manifest[rel] = {
                "size": path.stat().st_size,
                "sha256": h.hexdigest(),
            }
    return manifest


def assert_tree_unchanged(
    label: str,
    root: Path,
    expected: dict[str, dict[str, Any]],
) -> None:
    """Assert that every file and SHA-256 digest under `root` matches `expected`."""
    actual = hash_tree(root)
    if actual != expected:
        added = sorted(set(actual) - set(expected))
        removed = sorted(set(expected) - set(actual))
        changed = sorted(
            k for k in set(actual) & set(expected) if actual[k] != expected[k]
        )
        raise AssertionError(
            f"Preservation check failed for {label} ({root}): "
            f"added={added}, removed={removed}, changed={changed}"
        )


def make_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def write_random_key(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, os.urandom(32))
    finally:
        os.close(fd)
    os.chmod(path, 0o600)
    return path


def generate_self_signed_tls(
    tls_dir: Path,
    recorder: list[CommandRecord],
) -> tuple[Path, Path]:
    make_private_dir(tls_dir)
    cnf = tls_dir / "tls.cnf"
    cert = tls_dir / "cert.pem"
    key = tls_dir / "key.pem"
    cnf.write_text(
        "[req]\n"
        "distinguished_name=dn\n"
        "prompt=no\n"
        "x509_extensions=extensions\n"
        "[dn]\n"
        "CN=localhost\n"
        "[extensions]\n"
        "subjectAltName=DNS:localhost\n"
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature\n"
        "extendedKeyUsage=serverAuth\n",
        encoding="utf-8",
    )
    run_recorded(
        recorder,
        "generate-ephemeral-tls",
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-config",
            str(cnf),
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        umask=0o077,
    )
    os.chmod(key, 0o600)
    return cert, key


def build_project_spec(
    project_id: str,
    token_hex: str,
    *,
    economy_bytes: int | None = None,
    economy_reclaim_max_grant_bytes: int | None = None,
    store_key_file: Path | None = None,
    data_log_bytes: int = 2 * 1024 * 1024,
    sql_log_bytes: int = 2 * 1024 * 1024,
) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "id": project_id,
        "max_in_flight": 4,
        "max_live_keys_per_store": 256,
        "data_log_bytes": data_log_bytes,
        "sql_log_bytes": sql_log_bytes,
        "credentials": [
            {
                "id": "operator",
                "role": "admin",
                "expires_unix_seconds": EXPIRES_FAR_FUTURE,
                "token_sha256": hashlib.sha256(bytes.fromhex(token_hex)).hexdigest(),
            }
        ],
    }
    if economy_bytes is not None:
        spec["economy_data_bytes"] = economy_bytes
        if economy_reclaim_max_grant_bytes is not None:
            spec["economy_reclaim_max_grant_bytes"] = economy_reclaim_max_grant_bytes
    if store_key_file is not None:
        spec["store_key_file"] = str(store_key_file.resolve())
    return spec


def write_server_config(
    config_path: Path,
    *,
    data_root: Path,
    tls_cert: Path,
    tls_key: Path,
    projects: list[dict[str, Any]],
) -> Path:
    config = {
        "bind": "127.0.0.1:0",
        "data_root": str(data_root),
        "tls_cert": str(tls_cert),
        "tls_key": str(tls_key),
        "max_connections": 16,
        "timeout_ms": 5000,
        "projects": projects,
    }
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    return config_path


def wait_ready_port(process: subprocess.Popen[str], timeout_s: float = 10.0) -> int:
    assert process.stdout is not None
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        if not selector.select(timeout_s):
            stderr = process.stderr.read() if process.poll() is not None and process.stderr else ""
            raise RuntimeError(f"emda-server readiness timed out; stderr={stderr!r}")
        line = process.stdout.readline().strip()
    if not line.startswith("READY 127.0.0.1:"):
        stderr = process.stderr.read() if process.poll() is not None and process.stderr else ""
        raise RuntimeError(
            f"Unexpected emda-server startup line: {line!r}; stderr={stderr!r}"
        )
    return int(line.rsplit(":", 1)[1])


def stop_server(process: subprocess.Popen[str], label: str) -> int:
    if process.poll() is None:
        process.send_signal(signal.SIGTERM)
        try:
            rc = process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            rc = process.wait(timeout=5)
            raise RuntimeError(f"Server '{label}' did not exit cleanly on SIGTERM")
    else:
        rc = process.returncode
    if process.stdout is not None:
        process.stdout.close()
    if process.stderr is not None:
        process.stderr.close()
    if rc != 0:
        raise RuntimeError(f"Server {label!r} exited with status {rc}")
    return rc


def start_server(
    stack: ExitStack,
    binary: Path,
    config_path: Path,
    label: str,
    recorder: list[CommandRecord],
) -> tuple[subprocess.Popen[str], int]:
    command = [str(binary), str(config_path)]
    start = time.monotonic()
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        umask=0o077,
    )
    stack.callback(stop_server, process, label)
    port = wait_ready_port(process)
    elapsed = time.monotonic() - start
    recorder.append(
        CommandRecord(
            step=f"start-server:{label}",
            command=command,
            env_overrides={},
            returncode=0,
            duration_seconds=elapsed,
            stdout=f"READY 127.0.0.1:{port}",
            stderr="",
        )
    )
    return process, port


def load_sdk(candidate_source_dir: Path) -> Any:
    sdk_dir = str(candidate_source_dir / "sdk" / "python")
    if sdk_dir not in sys.path:
        sys.path.insert(0, sdk_dir)
    import emda_db  # type: ignore[import-not-found]

    return emda_db


def make_client(
    emda_db: Any,
    *,
    port: int,
    project: str,
    token: str,
    ca_file: Path,
) -> Any:
    return emda_db.Client(
        host="127.0.0.1",
        port=port,
        server_name="localhost",
        project=project,
        credential="operator",
        token=token,
        ca_file=str(ca_file),
        timeout=5,
    )


def populate_ordinary_v050(client: Any, server_error_cls: type[Exception]) -> dict[str, Any]:
    """Populate ordinary KV, Documents, and SQL on a v0.5.0 server."""
    status = client.project_status()
    assert status["storage"] == "open", f"Expected open storage, got {status}"

    # 1. Ordinary KV across key-length boundaries + overwrite + delete.
    for key, value in V050_KV_EXPECTED.items():
        if key == "k-overwrite":
            client.kv_put(key, b"before-v050")
        client.kv_put(key, value)
    for key in V050_KV_DELETED:
        client.kv_put(key, b"ephemeral-v050")
        client.kv_delete(key)

    # 2. Documents with typed schema + insert + replace + delete + schema check.
    client.document_create("items", DOCUMENT_SCHEMA)
    client.document_insert(
        "items", "doc-1", {"title": "alpha", "count": 1, "tags": ["v050"]}
    )
    client.document_insert("items", "doc-2", {"title": "beta", "count": 2})
    client.document_replace(
        "items",
        "doc-1",
        {"title": "alpha-updated", "count": 11, "tags": ["v050", "replaced"]},
    )
    client.document_insert("items", "doc-deleted", {"title": "temp", "count": 0})
    client.document_delete("items", "doc-deleted")
    _assert_server_error(
        server_error_cls,
        lambda: client.document_insert(
            "items", "doc-invalid", {"title": 123, "count": 1}
        ),
        context="v0.5.0 document schema rejection",
    )

    # 3. SQL DDL + parameterized DML + min i64 + UTF-8 + UPDATE + DELETE.
    client.sql(
        "CREATE TABLE ledger (id INT PRIMARY KEY, label TEXT, amount INT, ratio REAL)"
    )
    client.sql(
        "INSERT INTO ledger VALUES (?, ?, ?, ?)",
        [1, "opening", -(1 << 63), 0.25],
    )
    client.sql(
        "INSERT INTO ledger VALUES (?, ?, ?, ?)",
        [2, "çığ-utf8", 42, 1.5],
    )
    client.sql(
        "INSERT INTO ledger VALUES (?, ?, ?, ?)",
        [3, "remove-me", 99, 0.0],
    )
    client.sql("UPDATE ledger SET amount = ? WHERE id = ?", [100, 2])
    client.sql("DELETE FROM ledger WHERE id = ?", [3])

    verify_ordinary_v050_state(client, server_error_cls)
    usage = client.project_usage()
    assert usage["data"]["records_file_bytes"] > 0
    assert usage["sql"]["records_file_bytes"] > 0
    return {"status": status, "usage": usage}


def verify_ordinary_v050_state(
    client: Any,
    server_error_cls: type[Exception],
    *,
    include_candidate: bool = False,
) -> None:
    """Assert every v0.5.0 ordinary KV, Document, and SQL expectation."""
    for key, expected in V050_KV_EXPECTED.items():
        actual = client.kv_get(key)
        assert actual == expected, f"KV mismatch for {key!r}: {actual!r} != {expected!r}"
    for key in V050_KV_DELETED:
        actual = client.kv_get(key)
        assert actual is None, f"Expected tombstone None for {key!r}, got {actual!r}"

    doc1 = client.document_get("items", "doc-1")
    assert doc1 == {
        "title": "alpha-updated",
        "count": 11,
        "tags": ["v050", "replaced"],
    }, f"Unexpected doc-1: {doc1!r}"
    doc2 = client.document_get("items", "doc-2")
    assert doc2 == {"title": "beta", "count": 2}, f"Unexpected doc-2: {doc2!r}"
    assert client.document_get("items", "doc-deleted") is None
    _assert_server_error(
        server_error_cls,
        lambda: client.document_insert(
            "items", "doc-schema-check", {"title": False, "count": 5}
        ),
        context="document schema rejection after open",
    )

    rows = client.sql_read(
        "SELECT id, label, amount, ratio FROM ledger ORDER BY id"
    )["rows"]
    expected_rows = [
        [1, "opening", -(1 << 63), 0.25],
        [2, "çığ-utf8", 100, 1.5],
    ]
    if include_candidate:
        expected_rows.append([4, "candidate-row", 404, 2.75])
    assert rows == expected_rows, f"SQL mismatch: {rows!r} != {expected_rows!r}"
    _assert_server_error(
        server_error_cls,
        lambda: client.sql_read("DELETE FROM ledger WHERE id = 1"),
        expected_code="invalid_operation",
        context="sql_read rejects write",
    )


def apply_ordinary_candidate_writes(client: Any) -> None:
    """Apply post-upgrade/post-restore candidate writes across KV, Docs, SQL."""
    for key, value in CANDIDATE_KV_ADDITIONS.items():
        client.kv_put(key, value)
    client.document_insert(
        "items", "doc-cand", {"title": "candidate-added", "count": 99}
    )
    client.sql(
        "INSERT INTO ledger VALUES (?, ?, ?, ?)",
        [4, "candidate-row", 404, 2.75],
    )


def verify_ordinary_candidate_writes(client: Any) -> None:
    for key, expected in CANDIDATE_KV_ADDITIONS.items():
        actual = client.kv_get(key)
        assert actual == expected, f"Candidate KV mismatch for {key!r}: {actual!r}"
    doc_cand = client.document_get("items", "doc-cand")
    assert doc_cand == {"title": "candidate-added", "count": 99}, doc_cand
    rows = client.sql_read(
        "SELECT id, label, amount, ratio FROM ledger WHERE id = 4"
    )["rows"]
    assert rows == [[4, "candidate-row", 404, 2.75]], rows


def populate_economy_v050(
    client: Any, server_error_cls: type[Exception]
) -> dict[str, Any]:
    """Populate economy KV project on v0.5.0, including an economy_reclaim cycle."""
    status = client.project_status()
    assert status["storage"] == "open", status

    for key, value in V050_KV_EXPECTED.items():
        if key == "k-overwrite":
            client.kv_put(key, b"before-econ-v050")
        client.kv_put(key, value)
    for key in V050_KV_DELETED:
        client.kv_put(key, b"econ-ephemeral")
        client.kv_delete(key)

    # Confirm KV-only enforcement on economy project.
    _assert_server_error(
        server_error_cls,
        lambda: client.sql("SELECT 1"),
        expected_code="invalid_operation",
        context="economy project rejects SQL",
    )
    _assert_server_error(
        server_error_cls,
        lambda: client.document_create("items", {"fields": []}),
        expected_code="invalid_operation",
        context="economy project rejects documents",
    )

    reclaim_report = client.request(
        {"op": "economy_reclaim", "grant_bytes": ECONOMY_QUOTA_BYTES}
    )
    client.kv_put(V050_ECONOMY_POST_RECLAIM_KEY, V050_ECONOMY_POST_RECLAIM_VAL)
    verify_economy_v050_kv(client, expect_kv_only=True, server_error_cls=server_error_cls)
    usage = client.project_usage()
    return {"status": status, "reclaim_v050": reclaim_report, "usage": usage}


def verify_economy_v050_kv(
    client: Any,
    *,
    expect_kv_only: bool,
    server_error_cls: type[Exception],
) -> None:
    for key, expected in V050_KV_EXPECTED.items():
        actual = client.kv_get(key)
        assert actual == expected, f"Economy KV mismatch for {key!r}: {actual!r}"
    for key in V050_KV_DELETED:
        actual = client.kv_get(key)
        assert actual is None, f"Economy tombstone mismatch for {key!r}: {actual!r}"
    post_val = client.kv_get(V050_ECONOMY_POST_RECLAIM_KEY)
    assert post_val == V050_ECONOMY_POST_RECLAIM_VAL, post_val
    if expect_kv_only:
        _assert_server_error(
            server_error_cls,
            lambda: client.sql("SELECT 1"),
            expected_code="invalid_operation",
            context="economy project rejects SQL after open",
        )
        _assert_server_error(
            server_error_cls,
            lambda: client.document_create("items", {"fields": []}),
            expected_code="invalid_operation",
            context="economy project rejects documents after open",
        )


def _assert_server_error(
    server_error_cls: type[Exception],
    fn: Any,
    *,
    expected_code: str | None = None,
    context: str,
) -> None:
    try:
        fn()
    except server_error_cls as err:
        if expected_code is not None and getattr(err, "code", None) != expected_code:
            raise AssertionError(
                f"{context}: expected ServerError({expected_code!r}), got {err!r}"
            ) from err
        return
    raise AssertionError(f"{context}: expected ServerError but operation succeeded")


def run_drill(
    *,
    repo_root: Path,
    base_ref: str = DEFAULT_BASE_REF,
    candidate_ref: str = DEFAULT_CANDIDATE_REF,
    keep_temp: bool = False,
) -> dict[str, Any]:
    """Execute the full local 0.5.0 -> candidate upgrade and restore drill."""
    tls_ok, tls_info = check_hybrid_tls_support()
    if not tls_ok:
        raise RuntimeError(tls_info)

    recorder: list[CommandRecord] = []
    base_commit = resolve_git_commit(repo_root, base_ref, recorder)
    candidate_commit = resolve_git_commit(repo_root, candidate_ref, recorder)
    working_tree_status = read_git_status_short(repo_root, recorder)

    rustc_ver = run_recorded(recorder, "rustc-version", ["rustc", "--version"]).stdout.strip()
    cargo_ver = run_recorded(recorder, "cargo-version", ["cargo", "--version"]).stdout.strip()
    openssl_ver = run_recorded(recorder, "openssl-version", ["openssl", "version"]).stdout.strip()

    scratch_path = Path(tempfile.mkdtemp(prefix="emda-upgrade-drill-"))
    os.chmod(scratch_path, 0o700)
    results: dict[str, Any] = {
        "snapshot": {
            "repo_root": str(repo_root),
            "base_ref": base_ref,
            "base_commit": base_commit,
            "candidate_ref": candidate_ref,
            "candidate_commit": candidate_commit,
            "candidate_staged_via": f"git archive --format=tar {candidate_commit}",
            "working_tree_dirty_excluded": bool(working_tree_status),
            "working_tree_modified_count": len(working_tree_status),
        },
        "environment": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": sys.version.split()[0],
            "python_executable": sys.executable,
            "python_ssl": tls_info,
            "openssl_cli": openssl_ver,
            "rustc": rustc_ver,
            "cargo": cargo_ver,
        },
        "checks": {},
        "limitations_verified": [],
        "cleanup": {"keep_temp": keep_temp, "removed": False},
    }

    try:
        src_base = scratch_path / "src-base"
        src_cand = scratch_path / "src-candidate"
        target_base = scratch_path / "target-base"
        target_cand = scratch_path / "target-candidate"

        stage_git_archive(repo_root, base_commit, src_base, recorder)
        stage_git_archive(repo_root, candidate_commit, src_cand, recorder)

        bin_base = build_emda_server(src_base, target_base, "v0.5.0", recorder)
        bin_cand = build_emda_server(src_cand, target_cand, "candidate", recorder)

        emda_db = load_sdk(src_cand)
        tls_cert, tls_key = generate_self_signed_tls(scratch_path / "tls", recorder)

        keys_dir = make_private_dir(scratch_path / "keys")
        archive_key = write_random_key(keys_dir / "archive.key")
        restored_store_key = write_random_key(keys_dir / "restored-store.key")

        data_dir = make_private_dir(scratch_path / "data")
        cfg_dir = make_private_dir(scratch_path / "configs")
        archives_dir = make_private_dir(scratch_path / "archives")

        # Separate throwaway roots:
        # 1) orig-v050: populated by v0.5.0, NEVER opened by candidate (strictly preserved).
        # 2) inplace-v050: populated by v0.5.0, then directly opened in-place by candidate.
        orig_root = make_private_dir(data_dir / "orig-v050")
        inplace_root = make_private_dir(data_dir / "inplace-v050")

        # Explicitly prepare economy data directories via v0.5.0 CLI.
        for label, root in (("orig", orig_root), ("inplace", inplace_root)):
            econ_data = make_private_dir(root / "economy" / "data")
            make_private_dir(root / "economy")
            run_recorded(
                recorder,
                f"prepare-economy-data:{label}:v0.5.0",
                [str(bin_base), "prepare-economy-data", str(econ_data)],
                umask=0o077,
            )

        def dual_projects() -> list[dict[str, Any]]:
            return [
                build_project_spec("ordinary", TOKEN_ORDINARY),
                build_project_spec(
                    "economy",
                    TOKEN_ECONOMY,
                    economy_bytes=ECONOMY_QUOTA_BYTES,
                    economy_reclaim_max_grant_bytes=ECONOMY_QUOTA_BYTES,
                ),
            ]

        # ------------------------------------------------------------------
        # Phase 1: Populate orig-v050 and inplace-v050 with v0.5.0 server
        # ------------------------------------------------------------------
        for label, root in (("orig", orig_root), ("inplace", inplace_root)):
            cfg = write_server_config(
                cfg_dir / f"v050-{label}.json",
                data_root=root,
                tls_cert=tls_cert,
                tls_key=tls_key,
                projects=dual_projects(),
            )
            with ExitStack() as stack:
                _, port = start_server(stack, bin_base, cfg, f"v0.5.0-{label}", recorder)
                ord_client = make_client(
                    emda_db, port=port, project="ordinary", token=TOKEN_ORDINARY, ca_file=tls_cert
                )
                econ_client = make_client(
                    emda_db, port=port, project="economy", token=TOKEN_ECONOMY, ca_file=tls_cert
                )
                ord_info = populate_ordinary_v050(ord_client, emda_db.ServerError)
                econ_info = populate_economy_v050(econ_client, emda_db.ServerError)
                if label == "orig":
                    results["checks"]["phase1_v050_populate"] = {
                        "ordinary_usage": ord_info["usage"],
                        "economy_reclaim_v050": econ_info["reclaim_v050"],
                        "economy_usage": econ_info["usage"],
                    }

        # Capture exact pre-backup SHA-256 manifests of orig-v050.
        orig_ordinary_hashes = hash_tree(orig_root / "ordinary")
        orig_economy_hashes = hash_tree(orig_root / "economy")

        # ------------------------------------------------------------------
        # Phase 2: Copy backup & verification via supported CLI interfaces
        # ------------------------------------------------------------------
        ord_proj_archive = archives_dir / "ordinary-v050.archive"
        run_recorded(
            recorder,
            "backup:v0.5.0:encrypted-project-backup:ordinary",
            [
                str(bin_base),
                "encrypted-project-backup",
                str(orig_root / "ordinary"),
                str(ord_proj_archive),
                str(archive_key),
                str(PROJECT_ARCHIVE_MAX_BYTES),
                str(PROJECT_BACKUP_MAX_SCAN),
            ],
            umask=0o077,
        )
        assert (ord_proj_archive / "manifest").is_file()
        assert (ord_proj_archive / "data.emda").is_file()
        assert (ord_proj_archive / "sql.emda").is_file()

        verify_proj_data = run_recorded(
            recorder,
            "verify:candidate:encrypted-verify:ordinary-project-data",
            [
                str(bin_cand),
                "encrypted-verify",
                str(ord_proj_archive / "data.emda"),
                str(archive_key),
                str(PROJECT_ARCHIVE_MAX_BYTES),
            ],
        )
        verify_proj_sql = run_recorded(
            recorder,
            "verify:candidate:encrypted-verify:ordinary-project-sql",
            [
                str(bin_cand),
                "encrypted-verify",
                str(ord_proj_archive / "sql.emda"),
                str(archive_key),
                str(PROJECT_ARCHIVE_MAX_BYTES),
            ],
        )

        # Single-store encrypted backups of ordinary/data, ordinary/sql, economy/data.
        ord_data_emda = archives_dir / "ordinary-data-v050.emda"
        ord_sql_emda = archives_dir / "ordinary-sql-v050.emda"
        econ_data_emda = archives_dir / "economy-data-v050.emda"

        for step_name, src_store, dst_emda in (
            ("ordinary-data", orig_root / "ordinary" / "data", ord_data_emda),
            ("ordinary-sql", orig_root / "ordinary" / "sql", ord_sql_emda),
            ("economy-data", orig_root / "economy" / "data", econ_data_emda),
        ):
            run_recorded(
                recorder,
                f"backup:v0.5.0:encrypted-backup:{step_name}",
                [str(bin_base), "encrypted-backup", str(src_store), str(dst_emda), str(archive_key)],
                umask=0o077,
            )
            run_recorded(
                recorder,
                f"verify:candidate:encrypted-verify:{step_name}",
                [
                    str(bin_cand),
                    "encrypted-verify",
                    str(dst_emda),
                    str(archive_key),
                    str(PROJECT_ARCHIVE_MAX_BYTES),
                ],
            )

        # Concrete boundary check: encrypted-project-backup rejects economy project (no sql/).
        econ_proj_archive_attempt = archives_dir / "economy-project-attempt.archive"
        econ_proj_fail = run_recorded(
            recorder,
            "boundary:encrypted-project-backup-rejects-economy",
            [
                str(bin_base),
                "encrypted-project-backup",
                str(orig_root / "economy"),
                str(econ_proj_archive_attempt),
                str(archive_key),
                str(PROJECT_ARCHIVE_MAX_BYTES),
                str(PROJECT_BACKUP_MAX_SCAN),
            ],
            check=False,
            umask=0o077,
        )
        assert econ_proj_fail.returncode != 0, "Expected encrypted-project-backup to reject economy project"
        assert not econ_proj_archive_attempt.exists(), "Failed backup must not publish destination"
        results["limitations_verified"].append(
            {
                "id": "economy-encrypted-project-backup-unsupported",
                "detail": econ_proj_fail.stderr.strip(),
            }
        )

        # Preservation assertion #1: originals untouched by all backup operations.
        assert_tree_unchanged("orig-v050/ordinary (post-backup)", orig_root / "ordinary", orig_ordinary_hashes)
        assert_tree_unchanged("orig-v050/economy (post-backup)", orig_root / "economy", orig_economy_hashes)
        archives_hashes = hash_tree(archives_dir)

        results["checks"]["phase2_backups_and_verify"] = {
            "ordinary_project_data_verified": json.loads(verify_proj_data.stdout),
            "ordinary_project_sql_verified": json.loads(verify_proj_sql.stdout),
            "orig_ordinary_file_count": len(orig_ordinary_hashes),
            "orig_economy_file_count": len(orig_economy_hashes),
            "originals_preserved_after_backup": True,
        }

        # ------------------------------------------------------------------
        # Phase 3: Direct in-place upgrade (v0.5.0 -> candidate) on inplace-v050
        # ------------------------------------------------------------------
        cfg_inplace_cand = write_server_config(
            cfg_dir / "candidate-inplace.json",
            data_root=inplace_root,
            tls_cert=tls_cert,
            tls_key=tls_key,
            projects=dual_projects(),
        )
        with ExitStack() as stack:
            _, port = start_server(
                stack, bin_cand, cfg_inplace_cand, "candidate-inplace-1", recorder
            )
            ord_client = make_client(
                emda_db, port=port, project="ordinary", token=TOKEN_ORDINARY, ca_file=tls_cert
            )
            econ_client = make_client(
                emda_db, port=port, project="economy", token=TOKEN_ECONOMY, ca_file=tls_cert
            )
            verify_ordinary_v050_state(ord_client, emda_db.ServerError)
            verify_economy_v050_kv(
                econ_client, expect_kv_only=True, server_error_cls=emda_db.ServerError
            )
            apply_ordinary_candidate_writes(ord_client)
            for key, value in CANDIDATE_KV_ADDITIONS.items():
                econ_client.kv_put(key, value)
            econ_reclaim_cand = econ_client.request(
                {"op": "economy_reclaim", "grant_bytes": ECONOMY_QUOTA_BYTES}
            )

        # Restart candidate on inplace-v050 to prove post-upgrade persistence.
        with ExitStack() as stack:
            _, port = start_server(
                stack, bin_cand, cfg_inplace_cand, "candidate-inplace-2", recorder
            )
            ord_client = make_client(
                emda_db, port=port, project="ordinary", token=TOKEN_ORDINARY, ca_file=tls_cert
            )
            econ_client = make_client(
                emda_db, port=port, project="economy", token=TOKEN_ECONOMY, ca_file=tls_cert
            )
            verify_ordinary_v050_state(
                ord_client, emda_db.ServerError, include_candidate=True
            )
            verify_ordinary_candidate_writes(ord_client)
            verify_economy_v050_kv(
                econ_client, expect_kv_only=True, server_error_cls=emda_db.ServerError
            )
            for key, value in CANDIDATE_KV_ADDITIONS.items():
                assert econ_client.kv_get(key) == value

        # Post-upgrade candidate backup of upgraded ordinary project.
        ord_cand_archive = archives_dir / "ordinary-candidate.archive"
        run_recorded(
            recorder,
            "backup:candidate:encrypted-project-backup:ordinary-post-upgrade",
            [
                str(bin_cand),
                "encrypted-project-backup",
                str(inplace_root / "ordinary"),
                str(ord_cand_archive),
                str(archive_key),
                str(PROJECT_ARCHIVE_MAX_BYTES),
                str(PROJECT_BACKUP_MAX_SCAN),
            ],
            umask=0o077,
        )
        results["checks"]["phase3_direct_inplace_upgrade"] = {
            "ordinary_v050_data_readable_and_writable": True,
            "economy_v050_data_readable_and_writable": True,
            "economy_reclaim_candidate": econ_reclaim_cand,
            "persisted_across_candidate_restart": True,
            "post_upgrade_project_backup_ok": True,
        }

        # ------------------------------------------------------------------
        # Phase 4A: Candidate restores v0.5.0 project archive -> native encrypted
        # ------------------------------------------------------------------
        restored_enc_root = make_private_dir(data_dir / "restored-encrypted")
        restored_enc_project = restored_enc_root / "ordinary"
        run_recorded(
            recorder,
            "restore:candidate:encrypted-project-restore:ordinary",
            [
                str(bin_cand),
                "encrypted-project-restore",
                str(ord_proj_archive),
                str(restored_enc_project),
                str(archive_key),
                str(PROJECT_ARCHIVE_MAX_BYTES),
                str(PROJECT_RESTORE_MAX_SCAN),
                "--store-key-file",
                str(restored_store_key),
            ],
            umask=0o077,
        )
        # Non-overwrite safety check on existing restored destination.
        restored_enc_hashes_before = hash_tree(restored_enc_project)
        overwrite_attempt = run_recorded(
            recorder,
            "safety:encrypted-project-restore-refuses-existing-dest",
            [
                str(bin_cand),
                "encrypted-project-restore",
                str(ord_proj_archive),
                str(restored_enc_project),
                str(archive_key),
                str(PROJECT_ARCHIVE_MAX_BYTES),
                str(PROJECT_RESTORE_MAX_SCAN),
                "--store-key-file",
                str(restored_store_key),
            ],
            check=False,
            umask=0o077,
        )
        assert overwrite_attempt.returncode != 0
        assert_tree_unchanged(
            "restored-encrypted/ordinary (after refused overwrite)",
            restored_enc_project,
            restored_enc_hashes_before,
        )

        cfg_restored_enc = write_server_config(
            cfg_dir / "candidate-restored-encrypted.json",
            data_root=restored_enc_root,
            tls_cert=tls_cert,
            tls_key=tls_key,
            projects=[
                build_project_spec(
                    "ordinary",
                    TOKEN_ORDINARY,
                    store_key_file=restored_store_key,
                )
            ],
        )
        for boot in (1, 2):
            with ExitStack() as stack:
                _, port = start_server(
                    stack,
                    bin_cand,
                    cfg_restored_enc,
                    f"candidate-restored-encrypted-{boot}",
                    recorder,
                )
                client = make_client(
                    emda_db,
                    port=port,
                    project="ordinary",
                    token=TOKEN_ORDINARY,
                    ca_file=tls_cert,
                )
                verify_ordinary_v050_state(
                    client, emda_db.ServerError, include_candidate=(boot == 2)
                )
                if boot == 1:
                    apply_ordinary_candidate_writes(client)
                else:
                    verify_ordinary_candidate_writes(client)

        # ------------------------------------------------------------------
        # Phase 4B: Candidate restores v0.5.0 single-store archives -> plaintext
        # ------------------------------------------------------------------
        restored_plain_root = make_private_dir(data_dir / "restored-plain")
        restored_plain_ord = make_private_dir(restored_plain_root / "ordinary")
        run_recorded(
            recorder,
            "restore:candidate:encrypted-restore:ordinary-data",
            [
                str(bin_cand),
                "encrypted-restore",
                str(ord_data_emda),
                str(restored_plain_ord / "data"),
                str(archive_key),
            ],
            umask=0o077,
        )
        run_recorded(
            recorder,
            "restore:candidate:encrypted-restore:ordinary-sql",
            [
                str(bin_cand),
                "encrypted-restore",
                str(ord_sql_emda),
                str(restored_plain_ord / "sql"),
                str(archive_key),
            ],
            umask=0o077,
        )
        cfg_restored_plain = write_server_config(
            cfg_dir / "candidate-restored-plain.json",
            data_root=restored_plain_root,
            tls_cert=tls_cert,
            tls_key=tls_key,
            projects=[build_project_spec("ordinary", TOKEN_ORDINARY)],
        )
        for boot in (1, 2):
            with ExitStack() as stack:
                _, port = start_server(
                    stack,
                    bin_cand,
                    cfg_restored_plain,
                    f"candidate-restored-plain-{boot}",
                    recorder,
                )
                client = make_client(
                    emda_db,
                    port=port,
                    project="ordinary",
                    token=TOKEN_ORDINARY,
                    ca_file=tls_cert,
                )
                verify_ordinary_v050_state(
                    client, emda_db.ServerError, include_candidate=(boot == 2)
                )
                if boot == 1:
                    apply_ordinary_candidate_writes(client)
                else:
                    verify_ordinary_candidate_writes(client)

        # ------------------------------------------------------------------
        # Phase 4C: Candidate restores economy data/ archive & checks boundary
        # ------------------------------------------------------------------
        restored_econ_root = make_private_dir(data_dir / "restored-economy")
        restored_econ_proj = make_private_dir(restored_econ_root / "economy")
        run_recorded(
            recorder,
            "restore:candidate:encrypted-restore:economy-data",
            [
                str(bin_cand),
                "encrypted-restore",
                str(econ_data_emda),
                str(restored_econ_proj / "data"),
                str(archive_key),
            ],
            umask=0o077,
        )

        # Boundary check: opening a plain restored economy store directly in
        # economy mode must fail closed because checkpoint.selection is absent.
        cfg_restored_econ_mode = write_server_config(
            cfg_dir / "candidate-restored-economy-mode-attempt.json",
            data_root=restored_econ_root,
            tls_cert=tls_cert,
            tls_key=tls_key,
            projects=[
                build_project_spec(
                    "economy",
                    TOKEN_ECONOMY,
                    economy_bytes=ECONOMY_QUOTA_BYTES,
                )
            ],
        )
        econ_restore_mode_fail = run_recorded(
            recorder,
            "boundary:economy-mode-refuses-plain-encrypted-restore",
            [str(bin_cand), str(cfg_restored_econ_mode)],
            check=False,
            timeout=10,
            umask=0o077,
        )
        assert econ_restore_mode_fail.returncode != 0, (
            "Expected economy mode startup to refuse plain restored data without checkpoint.selection"
        )
        results["limitations_verified"].append(
            {
                "id": "economy-restore-requires-managed-checkpoint",
                "detail": econ_restore_mode_fail.stderr.strip(),
            }
        )

        # Recreate the index from the restored witnessed log. No ordinary
        # project or SQL store is involved in this recovery.
        data = restored_econ_proj / "data"
        log_before = hash_tree(data)["records.log"]
        rebuild = [str(bin_cand), "rebuild-economy-data", str(data)]
        run_recorded(recorder, "restore:rebuild-economy-data", rebuild, umask=0o077)
        assert hash_tree(data)["records.log"] == log_before
        assert (data / "checkpoint.selection").is_file()
        rebuilt = hash_tree(data)
        refused = run_recorded(
            recorder, "restore:refuse-rebuild-overwrite", rebuild,
            check=False, umask=0o077,
        )
        assert refused.returncode != 0
        assert_tree_unchanged("rebuilt economy", data, rebuilt)
        for boot in (1, 2):
            with ExitStack() as stack:
                _, port = start_server(
                    stack, bin_cand, cfg_restored_econ_mode,
                    f"candidate-restored-economy-{boot}", recorder,
                )
                client = make_client(
                    emda_db, port=port, project="economy",
                    token=TOKEN_ECONOMY, ca_file=tls_cert,
                )
                verify_economy_v050_kv(
                    client, expect_kv_only=True, server_error_cls=emda_db.ServerError
                )
                if boot == 1:
                    client.kv_put("after-rebuild", b"durable")
                else:
                    assert client.kv_get("after-rebuild") == b"durable"
                assert client.project_usage()["economy_data"]["limit_bytes"] == ECONOMY_QUOTA_BYTES
        # The shared volume guard creates a directory for each store.
        # In economy mode no SQL log, catalog, lock or witness may appear.
        assert not any((restored_econ_proj / "sql").iterdir()), "SQL files in economy project"

        # ------------------------------------------------------------------
        # Final Preservation Check: originals and v0.5.0 archives untouched
        # ------------------------------------------------------------------
        assert_tree_unchanged(
            "orig-v050/ordinary (final)", orig_root / "ordinary", orig_ordinary_hashes
        )
        assert_tree_unchanged(
            "orig-v050/economy (final)", orig_root / "economy", orig_economy_hashes
        )
        # Check every v0.5.0 archive we hashed earlier (ignoring ordinary-candidate.archive added in phase 3).
        current_archive_hashes = hash_tree(archives_dir)
        for rel, expected_entry in archives_hashes.items():
            assert current_archive_hashes.get(rel) == expected_entry, (
                f"Archive mutated: {rel}"
            )

        results["checks"]["phase4_restores_and_preservation"] = {
            "ordinary_encrypted_project_restore_ok": True,
            "ordinary_encrypted_project_non_overwrite_ok": True,
            "ordinary_plaintext_single_store_restore_ok": True,
            "economy_data_restore_kv_recovery_ok": True,
            "economy_rebuild_and_restart_ok": True,
            "originals_preserved_byte_for_byte": True,
            "v050_archives_preserved_byte_for_byte": True,
        }
        results["status"] = "PASS"
    finally:
        if not keep_temp and scratch_path.exists():
            shutil.rmtree(scratch_path)
            results["cleanup"]["removed"] = not scratch_path.exists()
        else:
            results["cleanup"]["scratch_path"] = str(scratch_path)

    results["commands"] = [rec.to_dict(scratch_path) for rec in recorder]
    return results


def format_summary(results: dict[str, Any]) -> str:
    snap = results["snapshot"]
    env = results["environment"]
    lines = [
        f"EMDA-DB Upgrade & Restore Drill: {results.get('status', 'UNKNOWN')}",
        f"  Base snapshot:      {snap['base_ref']} ({snap['base_commit']})",
        f"  Candidate snapshot: {snap['candidate_ref']} ({snap['candidate_commit']})",
        f"  Candidate staging:  {snap['candidate_staged_via']}",
        f"  Working tree dirty: {snap['working_tree_dirty_excluded']} "
        f"(entries excluded from git archive: {snap['working_tree_modified_count']})",
        f"  Environment:        {env['platform']} ({env['machine']}), "
        f"Python {env['python']} ({env['python_ssl']}), {env['rustc']}",
        f"  Commands recorded:  {len(results.get('commands', []))}",
        f"  Temp cleaned:       {results['cleanup']['removed']} (keep_temp={results['cleanup']['keep_temp']})",
    ]
    if results.get("limitations_verified"):
        lines.append("  Verified limitations:")
        for item in results["limitations_verified"]:
            lines.append(f"    - {item['id']}: {item['detail']}")
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run repeatable local 0.5.0 -> candidate upgrade and restore drill."
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Path to the EMDA-DB git repository (default: repo containing this script).",
    )
    parser.add_argument(
        "--base-ref",
        default=DEFAULT_BASE_REF,
        help=f"Git ref for released baseline (default: {DEFAULT_BASE_REF}).",
    )
    parser.add_argument(
        "--candidate-ref",
        default=DEFAULT_CANDIDATE_REF,
        help=f"Git ref for candidate snapshot staged via git archive (default: {DEFAULT_CANDIDATE_REF}).",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Optional path to write full structured JSON drill report.",
    )
    parser.add_argument(
        "--keep-temp",
        action="store_true",
        help="Keep temporary build and data directory on exit (default: remove).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not __debug__:
        raise SystemExit("The upgrade drill requires Python assertions enabled")
    try:
        results = run_drill(
            repo_root=args.repo.resolve(),
            base_ref=args.base_ref,
            candidate_ref=args.candidate_ref,
            keep_temp=args.keep_temp,
        )
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exception(exc)
        print(f"DRILL FAILED: {exc}", file=sys.stderr)
        return 1

    print(format_summary(results))
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(results, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(f"Wrote JSON report to {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
