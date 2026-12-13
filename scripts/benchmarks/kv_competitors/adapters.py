"""Engine adapters for SQLite, EMDA (Python SDK), Redis, PostgreSQL, and MongoDB.

Every adapter:
- Enforces explicit disposable target isolation before any network connection.
- Distinguishes transport and durable write settings, verifying server-observed
  durability configuration before running and failing loudly on mismatch.
- Never silently retries failed operations and never silently skips missing
  dependencies.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import importlib.util
import os
from pathlib import Path
import sqlite3
from typing import Any, Dict, Optional, Tuple

from .errors import (
    ConfigurationError,
    ExecutionError,
    IsolationError,
    MissingDependencyError,
)
from .isolation import (
    is_loopback_host,
    read_secret_from_env,
    require_disposable_opt_in,
    validate_emda_target,
    validate_endpoint,
    validate_key_prefix,
    validate_mongo_target,
    validate_postgres_target,
    validate_sqlite_dir,
    validate_sqlite_path,
    validate_sql_identifier,
)
from .stats import read_emda_sdk_version


class KvWorker(ABC):
    """Per-client KV connection/session with zero implicit retries."""

    @abstractmethod
    def get(self, key: str) -> Optional[bytes]:
        raise NotImplementedError

    @abstractmethod
    def put(self, key: str, value: bytes) -> None:
        raise NotImplementedError

    @abstractmethod
    def delete(self, key: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError

    def telemetry(self) -> Dict[str, object]:
        return {}


class KvAdapter(ABC):
    """Lifecycle and configuration contract shared across all KV engines."""

    engine: str
    supports_storage_reopen: bool = False

    def __init__(self, *, durability_mode: str, transport_mode: str, disposable: bool, cleanup: bool = True) -> None:
        self.durability_mode = durability_mode
        self.transport_mode = transport_mode
        self.disposable = disposable
        self.cleanup = cleanup

    @abstractmethod
    def validate_isolation(self) -> None:
        """Offline validation of disposable opt-in, target identifiers, and requested profile."""

    @abstractmethod
    def prepare_round(self, round_index: int) -> None:
        """Create/validate a fresh empty disposable target for one benchmark round."""

    @abstractmethod
    def open_worker(self, client_id: int) -> KvWorker:
        """Open a dedicated connection/session for one benchmark worker."""

    @abstractmethod
    def open_verifier(self) -> KvWorker:
        """Open a fresh connection/session to verify final KV state."""

    def reopen_for_verification(self) -> KvWorker:
        """Reopen storage (if supported) or open a fresh connection for verification."""
        return self.open_verifier()

    @abstractmethod
    def cleanup_round(self, round_index: int) -> bool:
        """Remove only the disposable fixture artifacts created for round_index."""

    @abstractmethod
    def engine_profile(self) -> Dict[str, object]:
        """Return structured engine, version, transport, and durability metadata."""

    @abstractmethod
    def isolation_metadata(self) -> Dict[str, object]:
        """Return redacted disposable target isolation metadata."""


def _round_key_prefix(base_prefix: str, round_index: int, *, engine: str) -> str:
    validate_key_prefix(base_prefix, engine=engine)
    stem = base_prefix[:-1]  # strip trailing ':'
    return validate_key_prefix(f"{stem}_r{round_index}:", engine=engine)


def _round_sql_ident(base_name: str, round_index: int, *, engine: str, label: str) -> str:
    validate_sql_identifier(base_name, engine=engine, label=label)
    return validate_sql_identifier(f"{base_name}_r{round_index}", engine=engine, label=label)


def _transport_kind(transport_mode: str, host: Optional[str], unix_socket: Optional[str]) -> Tuple[str, bool]:
    if transport_mode == "unix":
        return "unix_socket", False
    if unix_socket is not None:
        return "unix_socket", False
    locality = "loopback" if (host and is_loopback_host(host)) else "network"
    if transport_mode == "tls":
        return f"tls_{locality}", True
    if transport_mode == "tcp":
        return f"tcp_{locality}", False
    raise ConfigurationError(f"unsupported transport_mode {transport_mode!r}")


# ---------------------------------------------------------------------------
# 1. SQLite (embedded local file)
# ---------------------------------------------------------------------------

SQLITE_DURABILITY_PROFILES: Dict[str, Dict[str, object]] = {
    "wal_full": {
        "journal_mode": "wal",
        "synchronous": "FULL",
        "synchronous_code": 2,
        "durable_per_write": True,
    },
    "wal_extra": {
        "journal_mode": "wal",
        "synchronous": "EXTRA",
        "synchronous_code": 3,
        "durable_per_write": True,
    },
    "delete_full": {
        "journal_mode": "delete",
        "synchronous": "FULL",
        "synchronous_code": 2,
        "durable_per_write": True,
    },
    "wal_normal": {
        "journal_mode": "wal",
        "synchronous": "NORMAL",
        "synchronous_code": 1,
        "durable_per_write": False,
    },
    "memory_unsafe": {
        "journal_mode": "memory",
        "synchronous": "OFF",
        "synchronous_code": 0,
        "durable_per_write": False,
    },
}


class _SqliteWorker(KvWorker):
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def get(self, key: str) -> Optional[bytes]:
        row = self._conn.execute("SELECT v FROM kv WHERE k = ?", (key,)).fetchone()
        return None if row is None else bytes(row[0])

    def put(self, key: str, value: bytes) -> None:
        self._conn.execute(
            "INSERT INTO kv (k, v) VALUES (?, ?) "
            "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, sqlite3.Binary(value)),
        )

    def put_many(self, entries) -> None:
        values = ", ".join(["(?, ?)"] * len(entries))
        cursor = self._conn.execute(
            f"INSERT INTO kv (k, v) VALUES {values} ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            [item for pair in entries for item in pair],
        )
        if cursor.rowcount != len(entries):
            raise ExecutionError("sqlite: incomplete upsert")

    def delete(self, key: str) -> None:
        self._conn.execute("DELETE FROM kv WHERE k = ?", (key,))

    def close(self) -> None:
        self._conn.close()


class SqliteAdapter(KvAdapter):
    engine = "sqlite"
    supports_storage_reopen = True

    def __init__(
        self,
        *,
        db_dir: Path,
        disposable: bool,
        durability_mode: str = "wal_full",
        transport_mode: str = "embedded",
        busy_timeout_ms: int = 30000,
        cleanup: bool = True,
    ) -> None:
        super().__init__(
            durability_mode=durability_mode,
            transport_mode=transport_mode,
            disposable=disposable,
            cleanup=cleanup,
        )
        self.db_dir = Path(db_dir)
        self.busy_timeout_ms = busy_timeout_ms
        self._current_path: Optional[Path] = None
        self._observed: Dict[str, object] = {}

    def _round_path(self, round_index: int) -> Path:
        return self.db_dir / f"kvbench_disposable_round{round_index}.sqlite"

    def validate_isolation(self) -> None:
        self._validate_round(0)

    def _validate_round(self, round_index: int) -> None:
        require_disposable_opt_in(self.disposable, engine=self.engine)
        if self.transport_mode != "embedded":
            raise ConfigurationError(
                f"sqlite: unsupported transport_mode {self.transport_mode!r}; expected 'embedded'"
            )
        if self.durability_mode not in SQLITE_DURABILITY_PROFILES:
            raise ConfigurationError(
                f"sqlite: unsupported durability_mode {self.durability_mode!r}; "
                f"choose from {sorted(SQLITE_DURABILITY_PROFILES)}"
            )
        if isinstance(self.busy_timeout_ms, bool) or not isinstance(self.busy_timeout_ms, int) or self.busy_timeout_ms < 0:
            raise ConfigurationError("sqlite: busy_timeout_ms must be an integer >= 0")
        validate_sqlite_dir(self.db_dir)
        validate_sqlite_path(self._round_path(round_index), allow_existing=False)

    def _connect(self, path: Path) -> sqlite3.Connection:
        profile = SQLITE_DURABILITY_PROFILES[self.durability_mode]
        conn = sqlite3.connect(
            str(path),
            isolation_level=None,
            timeout=max(0.0, self.busy_timeout_ms / 1000.0),
        )
        try:
            conn.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
            conn.execute(f"PRAGMA synchronous={profile['synchronous']}")
            observed_sync = conn.execute("PRAGMA synchronous").fetchone()[0]
            if observed_sync != profile["synchronous_code"]:
                raise ConfigurationError(
                    f"sqlite: PRAGMA synchronous observed {observed_sync!r}, "
                    f"expected {profile['synchronous_code']!r}"
                )
        except BaseException:
            conn.close()
            raise
        return conn

    def prepare_round(self, round_index: int) -> None:
        self._validate_round(round_index)
        profile = SQLITE_DURABILITY_PROFILES[self.durability_mode]
        path = validate_sqlite_path(self._round_path(round_index), allow_existing=False)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Exclusive creation prevents two harnesses claiming the same round.
        with path.open("xb") as handle:
            self._identity = os.fstat(handle.fileno())

        conn = self._connect(path)
        try:
            journal_row = conn.execute(f"PRAGMA journal_mode={profile['journal_mode']}").fetchone()
            observed_journal = str(journal_row[0]).lower() if journal_row else None
            if observed_journal != profile["journal_mode"]:
                raise ConfigurationError(
                    f"sqlite: PRAGMA journal_mode observed {observed_journal!r}, "
                    f"expected {profile['journal_mode']!r}"
                )
            observed_sync = conn.execute("PRAGMA synchronous").fetchone()[0]
            observed_busy = conn.execute("PRAGMA busy_timeout").fetchone()[0]
            conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v BLOB NOT NULL)")
            count = conn.execute("SELECT COUNT(*) FROM kv").fetchone()[0]
            if count != 0:
                raise IsolationError(f"sqlite: newly created fixture table is not empty ({count} rows)")
            self._observed = {
                "journal_mode": observed_journal,
                "synchronous": observed_sync,
                "busy_timeout_ms": observed_busy,
                "isolation_level": "autocommit",
            }
        finally:
            conn.close()
        self._current_path = path

    def open_worker(self, client_id: int) -> KvWorker:
        if self._current_path is None:
            raise ExecutionError("sqlite: prepare_round must be called before open_worker")
        return _SqliteWorker(self._connect(self._current_path))

    def open_verifier(self) -> KvWorker:
        return self.open_worker(-1)

    def reopen_for_verification(self) -> KvWorker:
        if self._current_path is None:
            raise ExecutionError("sqlite: no active round path to reopen")
        path = validate_sqlite_path(self._current_path, allow_existing=True)
        conn = self._connect(path)
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise ExecutionError(f"sqlite: reopen PRAGMA integrity_check failed: {integrity!r}")
        except BaseException:
            conn.close()
            raise
        return _SqliteWorker(conn)

    def cleanup_round(self, round_index: int) -> bool:
        if not self.cleanup:
            return False
        path = validate_sqlite_path(self._round_path(round_index), allow_existing=True)
        if path != self._current_path or not os.path.samestat(path.lstat(), self._identity):
            raise IsolationError("sqlite: refusing cleanup of a replaced or unowned file")
        # SQLite removes its transient files on clean close. Never unlink
        # an unclaimed sidecar left by another process or interrupted run.
        for suffix in ("-wal", "-shm", "-journal"):
            if os.path.lexists(f"{path}{suffix}"):
                raise IsolationError("sqlite: unexpected sidecar after close, retaining fixture")
        path.unlink()
        self._current_path = None
        return True

    def engine_profile(self) -> Dict[str, object]:
        profile = SQLITE_DURABILITY_PROFILES[self.durability_mode]
        return {
            "engine": self.engine,
            "engine_version": sqlite3.sqlite_version,
            "driver": "stdlib sqlite3",
            "driver_version": sqlite3.sqlite_version,
            "transport": {
                "kind": "embedded_in_process",
                "encrypted": False,
                "connection_mode": "persistent_per_client",
                "details": {
                    "schema": "CREATE TABLE kv (k TEXT PRIMARY KEY, v BLOB NOT NULL)",
                },
            },
            "durability": {
                "mode": self.durability_mode,
                "durable_per_write": bool(profile["durable_per_write"]),
                "requested": {
                    "journal_mode": profile["journal_mode"],
                    "synchronous": profile["synchronous"],
                    "busy_timeout_ms": self.busy_timeout_ms,
                },
                "observed": dict(self._observed),
            },
        }

    def isolation_metadata(self) -> Dict[str, object]:
        return {
            "disposable": self.disposable,
            "db_dir": str(self.db_dir),
            "last_round_file": str(self._current_path) if self._current_path else None,
            "preflight_empty_verified": True,
        }


# ---------------------------------------------------------------------------
# 2. EMDA via Python SDK (sdk/python/emda_db.py)
# ---------------------------------------------------------------------------

def _load_emda_sdk(sdk_override: Optional[Any] = None) -> Any:
    if sdk_override is not None:
        return sdk_override
    try:
        import emda_db  # type: ignore[import-not-found]
        return emda_db
    except ModuleNotFoundError:
        pass
    sdk_path = Path(__file__).resolve().parents[3] / "sdk" / "python" / "emda_db.py"
    if not sdk_path.is_file():
        raise MissingDependencyError(
            f"emda: Python SDK not installed and not found at {str(sdk_path)!r}"
        )
    spec = importlib.util.spec_from_file_location("emda_db_local_sdk", sdk_path)
    if spec is None or spec.loader is None:
        raise MissingDependencyError(f"emda: could not load SDK from {str(sdk_path)!r}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _EmdaWorker(KvWorker):
    def __init__(
        self,
        *,
        client: Any,
        prefix: str,
        use_session: bool,
        max_session_requests: int,
        kv_layout: Optional[str] = None,
    ) -> None:
        self._client = client
        self._prefix = prefix
        self._use_session = use_session
        self._max_session_requests = max_session_requests
        self._kv_layout = kv_layout
        self._session: Optional[Any] = client.open_session() if use_session else None
        self._session_remaining = max_session_requests if use_session else 0
        self._planned_session_rotations = 0

    def _target(self) -> Any:
        if not self._use_session:
            return self._client
        if self._session is None:
            raise ExecutionError("emda: session is closed")
        if self._session_remaining <= 0:
            # Planned rotation strictly BEFORE issuing the next request; never retries errors.
            self._session.close()
            self._session = self._client.open_session()
            self._session_remaining = self._max_session_requests
            self._planned_session_rotations += 1
        self._session_remaining -= 1
        return self._session

    def get(self, key: str) -> Optional[bytes]:
        return self._target().kv_get(self._prefix + key, kv_layout=self._kv_layout)

    def put(self, key: str, value: bytes) -> None:
        self._target().kv_put(self._prefix + key, value, kv_layout=self._kv_layout)

    def put_many(self, entries) -> None:
        if self._kv_layout is not None:
            raise ExecutionError("emda: atomic writes require an unsharded store")
        self._target().kv_put_many([(self._prefix + key, value) for key, value in entries])

    def delete(self, key: str) -> None:
        self._target().kv_delete(self._prefix + key, kv_layout=self._kv_layout)

    def close(self) -> None:
        if self._session is not None:
            self._session.close()
            self._session = None

    def telemetry(self) -> Dict[str, object]:
        return {
            "planned_session_rotations": self._planned_session_rotations,
            "retries": 0,
        }


class EmdaAdapter(KvAdapter):
    engine = "emda"
    supports_storage_reopen = False

    def __init__(
        self,
        *,
        host: Optional[str],
        port: Optional[int],
        server_name: str,
        ca_file: str,
        project: str,
        credential: str,
        token_env: str,
        key_prefix: str,
        disposable: bool,
        transport_mode: str = "tls_session",
        durability_mode: str = "durable",
        timeout_seconds: float = 10.0,
        kv_layout: Optional[str] = None,
        cleanup: bool = True,
        _sdk_module: Optional[Any] = None,
    ) -> None:
        super().__init__(
            durability_mode=durability_mode,
            transport_mode=transport_mode,
            disposable=disposable,
            cleanup=cleanup,
        )
        self.host = host
        self.port = port
        self.server_name = server_name
        self.ca_file = ca_file
        self.project = project
        self.credential = credential
        self.token_env = token_env
        self.key_prefix = key_prefix
        self.timeout_seconds = timeout_seconds
        self.kv_layout = kv_layout
        self._sdk_override = _sdk_module
        self._sdk: Optional[Any] = None
        self._client: Optional[Any] = None
        self._round_prefix: Optional[str] = None
        self._project_status: Dict[str, object] = {}

    def validate_isolation(self) -> None:
        require_disposable_opt_in(self.disposable, engine=self.engine)
        validate_endpoint(self.host, self.port, engine=self.engine)
        validate_emda_target(project=self.project, key_prefix=self.key_prefix)
        if self.transport_mode not in ("tls_session", "tls_per_request"):
            raise ConfigurationError(
                f"emda: unsupported transport_mode {self.transport_mode!r}; "
                "choose 'tls_session' or 'tls_per_request'"
            )
        if self.durability_mode != "durable":
            raise ConfigurationError(
                f"emda: unsupported durability_mode {self.durability_mode!r}; "
                "EMDA-DB only supports 'durable' writes"
            )
        if not self.server_name or not self.credential or not self.ca_file:
            raise IsolationError("emda: server_name, credential, and ca_file are required")
        if not self.token_env:
            raise IsolationError("emda: token_env (environment variable name) is required")

    def _build_client(self) -> Any:
        sdk = _load_emda_sdk(self._sdk_override)
        self._sdk = sdk
        token = read_secret_from_env(self.token_env, engine=self.engine, label="token", required=True)
        return sdk.Client(
            host=self.host,
            port=self.port,
            server_name=self.server_name,
            project=self.project,
            credential=self.credential,
            token=token,
            ca_file=self.ca_file,
            timeout=self.timeout_seconds,
        )

    def prepare_round(self, round_index: int) -> None:
        self.validate_isolation()
        self._round_prefix = _round_key_prefix(self.key_prefix, round_index, engine=self.engine)
        self._client = self._build_client()
        status = self._client.project_status()
        if not isinstance(status, dict):
            raise ConfigurationError(f"emda: unexpected project_status response: {status!r}")
        self._project_status = {
            k: v for k, v in status.items() if k not in ("token", "secret", "credentials")
        }
        page = self._client.kv_keys(prefix=self._round_prefix, limit=1)
        if page.get("keys"):
            raise IsolationError(
                f"emda: disposable prefix {self._round_prefix!r} is not empty "
                f"(found key {page['keys'][0]!r})"
            )

    def open_worker(self, client_id: int) -> KvWorker:
        if self._client is None or self._round_prefix is None:
            raise ExecutionError("emda: prepare_round must be called before open_worker")
        max_reqs = int(getattr(self._sdk, "_MAX_SESSION_REQUESTS", 8192))
        return _EmdaWorker(
            client=self._client,
            prefix=self._round_prefix,
            use_session=(self.transport_mode == "tls_session"),
            max_session_requests=max_reqs,
            kv_layout=self.kv_layout,
        )

    def open_verifier(self) -> KvWorker:
        return self.open_worker(-1)

    def cleanup_round(self, round_index: int) -> bool:
        if not self.cleanup or self._client is None:
            return False
        prefix = _round_key_prefix(self.key_prefix, round_index, engine=self.engine)
        deleted_any = False
        after = None
        while True:
            page = self._client.kv_keys(prefix=prefix, after=after, limit=128)
            keys = page.get("keys") or []
            for key in keys:
                if not key.startswith(prefix):
                    raise IsolationError(f"emda: refusing to delete key outside prefix: {key!r}")
                self._client.kv_delete(key, kv_layout=self.kv_layout)
                deleted_any = True
            after = page.get("next_after")
            if after is None:
                break
        return deleted_any

    def engine_profile(self) -> Dict[str, object]:
        locality = "loopback" if (self.host and is_loopback_host(self.host)) else "network"
        sdk_version = read_emda_sdk_version() or "unknown"
        protocol_version = getattr(self._sdk, "PROTOCOL_VERSION", 1) if self._sdk else 1
        server_version = (
            self._project_status.get("version")
            or self._project_status.get("server_version")
            or "unknown"
        )
        return {
            "engine": self.engine,
            "engine_version": server_version,
            "driver": "emda_db (Python SDK)",
            "driver_version": sdk_version,
            "transport": {
                "kind": f"tls_1_3_hybrid_pq_{locality}",
                "encrypted": True,
                "connection_mode": (
                    "persistent_session_per_client"
                    if self.transport_mode == "tls_session"
                    else "per_request_tls_handshake"
                ),
                "details": {
                    "protocol_version": protocol_version,
                    "tls_group": getattr(self._sdk, "_GROUP", "X25519MLKEM768"),
                    "tls_cipher": getattr(self._sdk, "_CIPHER", "TLS_AES_256_GCM_SHA384"),
                    "alpn": getattr(self._sdk, "_SESSION_ALPN", "emda-session-v1")
                    if self.transport_mode == "tls_session"
                    else None,
                    "transport_mode": self.transport_mode,
                    "kv_layout": self.kv_layout,
                },
            },
            "durability": {
                "mode": self.durability_mode,
                "durable_per_write": True,
                "requested": {"mode": "durable", "retries": 0},
                "observed": {
                    "server_enforced_durable_commit": True,
                    "project_status": dict(self._project_status),
                },
            },
        }

    def isolation_metadata(self) -> Dict[str, object]:
        return {
            "disposable": self.disposable,
            "project": self.project,
            "credential": self.credential,
            "auth_configured": bool(self.token_env),
            "key_prefix": self._round_prefix or self.key_prefix,
            "preflight_empty_verified": True,
        }


# ---------------------------------------------------------------------------
# 3. Redis (redis-py, explicit AOF always vs relaxed profiles, zero retries)
# ---------------------------------------------------------------------------

REDIS_DURABILITY_PROFILES: Dict[str, Dict[str, object]] = {
    "aof_always": {
        "durable_per_write": True,
        "required_config": {
            "appendonly": "yes",
            "appendfsync": "always",
            "no-appendfsync-on-rewrite": "no",
        },
    },
    "aof_everysec": {
        "durable_per_write": False,
        "required_config": {
            "appendonly": "yes",
            "appendfsync": "everysec",
        },
    },
    "memory_only": {
        "durable_per_write": False,
        "required_config": {
            "appendonly": "no",
            "save": "",
        },
    },
}


class _RedisWorker(KvWorker):
    def __init__(self, client: Any, prefix_bytes: bytes) -> None:
        self._client = client
        self._prefix = prefix_bytes

    def get(self, key: str) -> Optional[bytes]:
        val = self._client.get(self._prefix + key.encode("utf-8"))
        return None if val is None else bytes(val)

    def put(self, key: str, value: bytes) -> None:
        ok = self._client.set(self._prefix + key.encode("utf-8"), value)
        if ok is not True:
            raise ExecutionError(f"redis: SET returned non-True acknowledgement: {ok!r}")

    def put_many(self, entries) -> None:
        mapping = {self._prefix + k.encode("utf-8"): v for k, v in entries}
        if self._client.mset(mapping) is not True:
            raise ExecutionError("redis: missing MSET acknowledgement")

    def delete(self, key: str) -> None:
        self._client.delete(self._prefix + key.encode("utf-8"))

    def close(self) -> None:
        self._client.close()


class RedisAdapter(KvAdapter):
    engine = "redis"
    supports_storage_reopen = False

    def __init__(
        self,
        *,
        host: Optional[str] = None,
        port: Optional[int] = None,
        unix_socket: Optional[str] = None,
        db: int = 0,
        key_prefix: str,
        disposable: bool,
        transport_mode: str = "tcp",
        durability_mode: str = "aof_always",
        password_env: Optional[str] = None,
        ca_file: Optional[str] = None,
        timeout_seconds: float = 15.0,
        cleanup: bool = True,
        _driver: Optional[Any] = None,
    ) -> None:
        super().__init__(
            durability_mode=durability_mode,
            transport_mode=transport_mode,
            disposable=disposable,
            cleanup=cleanup,
        )
        self.host = host
        self.port = port
        self.unix_socket = unix_socket
        self.db = db
        self.key_prefix = key_prefix
        self.password_env = password_env
        self.ca_file = ca_file
        self.timeout_seconds = timeout_seconds
        self._driver_override = _driver
        self._driver: Optional[Any] = None
        self._round_prefix: Optional[str] = None
        self._observed_config: Dict[str, str] = {}
        self._server_version: Optional[str] = None

    def validate_isolation(self) -> None:
        require_disposable_opt_in(self.disposable, engine=self.engine)
        validate_endpoint(self.host, self.port, self.unix_socket, engine=self.engine)
        validate_key_prefix(self.key_prefix, engine=self.engine)
        _transport_kind(self.transport_mode, self.host, self.unix_socket)
        if self.durability_mode not in REDIS_DURABILITY_PROFILES:
            raise ConfigurationError(
                f"redis: unsupported durability_mode {self.durability_mode!r}; "
                f"choose from {sorted(REDIS_DURABILITY_PROFILES)}"
            )
        if isinstance(self.db, bool) or not isinstance(self.db, int) or self.db < 0:
            raise ConfigurationError("redis: db must be an integer >= 0")

    def _load_driver(self) -> Any:
        if self._driver_override is not None:
            return self._driver_override
        try:
            import redis  # type: ignore[import-not-found]
            return redis
        except ModuleNotFoundError as exc:
            raise MissingDependencyError(
                "redis: optional driver 'redis' is not installed (see scripts/benchmark-requirements.txt)"
            ) from exc

    def _connect(self) -> Any:
        driver = self._load_driver()
        self._driver = driver
        password = read_secret_from_env(
            self.password_env, engine=self.engine, label="password", required=False
        )
        kwargs: Dict[str, Any] = {
            "db": self.db,
            "password": password,
            "socket_timeout": self.timeout_seconds,
            "socket_connect_timeout": min(self.timeout_seconds, 10.0),
            "retry_on_timeout": False,
            "decode_responses": False,
        }
        # Disable driver-level retries explicitly when real redis-py backoff/retry types exist.
        backoff_mod = getattr(driver, "backoff", None)
        retry_mod = getattr(driver, "retry", None)
        if backoff_mod is not None and retry_mod is not None:
            kwargs["retry"] = retry_mod.Retry(backoff_mod.NoBackoff(), 0)
        elif hasattr(driver, "Retry") and hasattr(driver, "NoBackoff"):
            kwargs["retry"] = driver.Retry(driver.NoBackoff(), 0)

        if self.unix_socket is not None:
            kwargs["unix_socket_path"] = self.unix_socket
        else:
            kwargs["host"] = self.host
            kwargs["port"] = self.port
            if self.transport_mode == "tls":
                kwargs["ssl"] = True
                if self.ca_file:
                    kwargs["ssl_ca_certs"] = self.ca_file
        return driver.Redis(**kwargs)

    def prepare_round(self, round_index: int) -> None:
        self.validate_isolation()
        self._round_prefix = _round_key_prefix(self.key_prefix, round_index, engine=self.engine)
        profile = REDIS_DURABILITY_PROFILES[self.durability_mode]
        required: Dict[str, str] = profile["required_config"]  # type: ignore[assignment]

        conn = self._connect()
        try:
            if not conn.ping():
                raise ExecutionError("redis: PING failed")
            observed: Dict[str, str] = {}
            for param in ("appendonly", "appendfsync", "no-appendfsync-on-rewrite", "save"):
                cfg = conn.config_get(param)
                if not isinstance(cfg, dict) or param not in cfg:
                    raise ConfigurationError(
                        f"redis: server did not report CONFIG GET {param!r}: {cfg!r}"
                    )
                observed[param] = str(cfg[param])
            mismatches = {
                k: {"expected": v, "observed": observed.get(k)}
                for k, v in required.items()
                if observed.get(k) != v
            }
            if mismatches:
                raise ConfigurationError(
                    f"redis: durability_mode={self.durability_mode!r} mismatch: {mismatches}"
                )
            self._observed_config = observed
            server_info = conn.info("server")
            self._server_version = str(server_info.get("redis_version", "unknown"))

            match_pattern = (self._round_prefix + "*").encode("utf-8")
            cursor = 0
            while True:
                cursor, keys = conn.scan(cursor=cursor, match=match_pattern, count=100)
                if keys:
                    raise IsolationError(
                        f"redis: disposable prefix {self._round_prefix!r} is not empty "
                        f"(found {len(keys)} existing keys)"
                    )
                if cursor == 0:
                    break
        finally:
            conn.close()

    def open_worker(self, client_id: int) -> KvWorker:
        if self._round_prefix is None:
            raise ExecutionError("redis: prepare_round must be called before open_worker")
        return _RedisWorker(self._connect(), self._round_prefix.encode("utf-8"))

    def open_verifier(self) -> KvWorker:
        return self.open_worker(-1)

    def cleanup_round(self, round_index: int) -> bool:
        if not self.cleanup:
            return False
        prefix = _round_key_prefix(self.key_prefix, round_index, engine=self.engine)
        pattern = (prefix + "*").encode("utf-8")
        prefix_bytes = prefix.encode("utf-8")
        deleted_any = False
        conn = self._connect()
        try:
            cursor = 0
            while True:
                cursor, keys = conn.scan(cursor=cursor, match=pattern, count=256)
                if keys:
                    for key in keys:
                        key_bytes = key if isinstance(key, bytes) else str(key).encode("utf-8")
                        if not key_bytes.startswith(prefix_bytes):
                            raise IsolationError(f"redis: refusing to delete key outside prefix: {key!r}")
                    conn.delete(*keys)
                    deleted_any = True
                if cursor == 0:
                    break
        finally:
            conn.close()
        return deleted_any

    def engine_profile(self) -> Dict[str, object]:
        kind, encrypted = _transport_kind(self.transport_mode, self.host, self.unix_socket)
        profile = REDIS_DURABILITY_PROFILES[self.durability_mode]
        return {
            "engine": self.engine,
            "engine_version": self._server_version or "unknown",
            "driver": "redis-py",
            "driver_version": getattr(self._driver, "__version__", "unknown") if self._driver else "unknown",
            "transport": {
                "kind": kind,
                "encrypted": encrypted,
                "connection_mode": "persistent_per_client",
                "details": {
                    "db": self.db,
                    "retries": 0,
                    "retry_on_timeout": False,
                },
            },
            "durability": {
                "mode": self.durability_mode,
                "durable_per_write": bool(profile["durable_per_write"]),
                "requested": dict(profile["required_config"]),  # type: ignore[arg-type]
                "observed": dict(self._observed_config),
            },
        }

    def isolation_metadata(self) -> Dict[str, object]:
        return {
            "disposable": self.disposable,
            "db": self.db,
            "key_prefix": self._round_prefix or self.key_prefix,
            "auth_configured": bool(self.password_env),
            "preflight_empty_verified": True,
        }


# ---------------------------------------------------------------------------
# 4. PostgreSQL (psycopg v3, autocommit, explicit durability verification)
# ---------------------------------------------------------------------------

POSTGRES_DURABILITY_PROFILES: Dict[str, Dict[str, object]] = {
    "durable": {
        "durable_per_write": True,
        "required_fsync": "on",
        "required_full_page_writes": "on",
        "allowed_synchronous_commit": ("on", "remote_write", "remote_apply"),
    },
    "async_commit": {
        "durable_per_write": False,
        "required_fsync": "on",
        "required_full_page_writes": "on",
        "allowed_synchronous_commit": ("off",),
    },
}


class _PostgresWorker(KvWorker):
    def __init__(self, conn: Any, table: str) -> None:
        self._conn = conn
        self._select_sql = f"SELECT v FROM {table} WHERE k = %s"
        self._upsert_sql = (
            f"INSERT INTO {table} (k, v) VALUES (%s, %s) "
            "ON CONFLICT (k) DO UPDATE SET v = EXCLUDED.v"
        )
        self._delete_sql = f"DELETE FROM {table} WHERE k = %s"

    def get(self, key: str) -> Optional[bytes]:
        row = self._conn.execute(self._select_sql, (key,)).fetchone()
        return None if row is None else bytes(row[0])

    def put(self, key: str, value: bytes) -> None:
        self._conn.execute(self._upsert_sql, (key, value))

    def put_many(self, entries) -> None:
        values = ", ".join(["(%s, %s)"] * len(entries))
        cursor = self._conn.execute(
            self._upsert_sql.replace("(%s, %s)", values),
            [item for pair in entries for item in pair],
        )
        if cursor.rowcount != len(entries):
            raise ExecutionError("postgres: incomplete upsert")

    def delete(self, key: str) -> None:
        self._conn.execute(self._delete_sql, (key,))

    def close(self) -> None:
        self._conn.close()


class PostgresAdapter(KvAdapter):
    engine = "postgres"
    supports_storage_reopen = False

    def __init__(
        self,
        *,
        host: Optional[str] = None,
        port: Optional[int] = None,
        unix_socket: Optional[str] = None,
        database: str,
        user: str,
        table: str,
        disposable: bool,
        password_env: Optional[str] = None,
        transport_mode: str = "tcp",
        sslmode: Optional[str] = None,
        durability_mode: str = "durable",
        timeout_seconds: float = 15.0,
        cleanup: bool = True,
        _driver: Optional[Any] = None,
    ) -> None:
        super().__init__(
            durability_mode=durability_mode,
            transport_mode=transport_mode,
            disposable=disposable,
            cleanup=cleanup,
        )
        self.host = host
        self.port = port
        self.unix_socket = unix_socket
        self.database = database
        self.user = user
        self.table = table
        self.password_env = password_env
        self.sslmode = sslmode
        self.timeout_seconds = timeout_seconds
        self._driver_override = _driver
        self._driver: Optional[Any] = None
        self._round_table: Optional[str] = None
        self._observed: Dict[str, object] = {}
        self._server_version: Optional[str] = None

    def _effective_sslmode(self) -> str:
        if self.sslmode:
            return self.sslmode
        return "require" if self.transport_mode == "tls" else "disable"

    def validate_isolation(self) -> None:
        require_disposable_opt_in(self.disposable, engine=self.engine)
        validate_endpoint(self.host, self.port, self.unix_socket, engine=self.engine)
        validate_postgres_target(database=self.database, table=self.table)
        _transport_kind(self.transport_mode, self.host, self.unix_socket)
        if not self.user:
            raise IsolationError("postgres: explicit user is required")
        if self.durability_mode not in POSTGRES_DURABILITY_PROFILES:
            raise ConfigurationError(
                f"postgres: unsupported durability_mode {self.durability_mode!r}; "
                f"choose from {sorted(POSTGRES_DURABILITY_PROFILES)}"
            )

    def _load_driver(self) -> Any:
        if self._driver_override is not None:
            return self._driver_override
        try:
            import psycopg  # type: ignore[import-not-found]
            return psycopg
        except ModuleNotFoundError as exc:
            raise MissingDependencyError(
                "postgres: optional driver 'psycopg' (v3) is not installed "
                "(see scripts/benchmark-requirements.txt)"
            ) from exc

    def _connect(self) -> Any:
        driver = self._load_driver()
        self._driver = driver
        password = read_secret_from_env(
            self.password_env, engine=self.engine, label="password", required=False
        )
        kwargs: Dict[str, Any] = {
            "dbname": self.database,
            "user": self.user,
            "autocommit": True,
            "prepare_threshold": 0,
            "connect_timeout": max(1, int(self.timeout_seconds)),
            "sslmode": self._effective_sslmode(),
        }
        if password is not None:
            kwargs["password"] = password
        if self.unix_socket is not None:
            kwargs["host"] = self.unix_socket
        else:
            kwargs["host"] = self.host
            kwargs["port"] = self.port
        return driver.connect(**kwargs)

    def _verify_session_durability(self, conn: Any) -> Dict[str, str]:
        profile = POSTGRES_DURABILITY_PROFILES[self.durability_mode]
        if self.durability_mode == "async_commit":
            conn.execute("SET synchronous_commit = off")
        observed = {
            "fsync": str(conn.execute("SHOW fsync").fetchone()[0]),
            "synchronous_commit": str(conn.execute("SHOW synchronous_commit").fetchone()[0]),
            "full_page_writes": str(conn.execute("SHOW full_page_writes").fetchone()[0]),
            "wal_level": str(conn.execute("SHOW wal_level").fetchone()[0]),
        }
        if observed["fsync"] != profile["required_fsync"]:
            raise ConfigurationError(
                f"postgres: SHOW fsync observed {observed['fsync']!r}, expected {profile['required_fsync']!r}"
            )
        if observed["full_page_writes"] != profile["required_full_page_writes"]:
            raise ConfigurationError(
                f"postgres: SHOW full_page_writes observed {observed['full_page_writes']!r}, "
                f"expected {profile['required_full_page_writes']!r}"
            )
        allowed_sync = profile["allowed_synchronous_commit"]
        if observed["synchronous_commit"] not in allowed_sync:  # type: ignore[operator]
            raise ConfigurationError(
                f"postgres: SHOW synchronous_commit observed {observed['synchronous_commit']!r}, "
                f"expected one of {allowed_sync!r}"
            )
        return observed

    def prepare_round(self, round_index: int) -> None:
        self.validate_isolation()
        self._round_table = _round_sql_ident(
            self.table, round_index, engine=self.engine, label="table"
        )
        conn = self._connect()
        try:
            self._server_version = str(conn.execute("SHOW server_version").fetchone()[0])
            self._observed = self._verify_session_durability(conn)
            existing = conn.execute("SELECT to_regclass(%s)", (self._round_table,)).fetchone()[0]
            if existing is not None:
                raise IsolationError(
                    f"postgres: disposable table {self._round_table!r} already exists"
                )
            conn.execute(
                f"CREATE TABLE {self._round_table} (k TEXT PRIMARY KEY, v BYTEA NOT NULL)"
            )
        finally:
            conn.close()

    def open_worker(self, client_id: int) -> KvWorker:
        if self._round_table is None:
            raise ExecutionError("postgres: prepare_round must be called before open_worker")
        conn = self._connect()
        try:
            self._verify_session_durability(conn)
        except BaseException:
            conn.close()
            raise
        return _PostgresWorker(conn, self._round_table)

    def open_verifier(self) -> KvWorker:
        return self.open_worker(-1)

    def cleanup_round(self, round_index: int) -> bool:
        if not self.cleanup:
            return False
        table = _round_sql_ident(self.table, round_index, engine=self.engine, label="table")
        conn = self._connect()
        try:
            conn.execute(f"DROP TABLE IF EXISTS {table}")
        finally:
            conn.close()
        return True

    def engine_profile(self) -> Dict[str, object]:
        kind, encrypted = _transport_kind(self.transport_mode, self.host, self.unix_socket)
        profile = POSTGRES_DURABILITY_PROFILES[self.durability_mode]
        return {
            "engine": self.engine,
            "engine_version": self._server_version or "unknown",
            "driver": "psycopg",
            "driver_version": getattr(self._driver, "__version__", "unknown") if self._driver else "unknown",
            "transport": {
                "kind": kind,
                "encrypted": encrypted,
                "connection_mode": "persistent_per_client",
                "details": {
                    "sslmode": self._effective_sslmode(),
                    "autocommit": True,
                    "prepare_threshold": 0,
                },
            },
            "durability": {
                "mode": self.durability_mode,
                "durable_per_write": bool(profile["durable_per_write"]),
                "requested": {
                    "fsync": profile["required_fsync"],
                    "full_page_writes": profile["required_full_page_writes"],
                    "synchronous_commit_in": list(profile["allowed_synchronous_commit"]),  # type: ignore[arg-type]
                },
                "observed": dict(self._observed),
            },
        }

    def isolation_metadata(self) -> Dict[str, object]:
        return {
            "disposable": self.disposable,
            "database": self.database,
            "table": self._round_table or self.table,
            "auth_configured": bool(self.password_env),
            "preflight_empty_verified": True,
        }


# ---------------------------------------------------------------------------
# 5. MongoDB (pymongo, retryWrites=False, retryReads=False, explicit WriteConcern)
# ---------------------------------------------------------------------------

MONGO_DURABILITY_PROFILES: Dict[str, Dict[str, object]] = {
    "journaled": {
        "durable_per_write": True,
        "w": 1,
        "j": True,
    },
    "majority_journaled": {
        "durable_per_write": True,
        "w": "majority",
        "j": True,
    },
    "ack_no_journal": {
        "durable_per_write": False,
        "w": 1,
        "j": False,
    },
}


class _MongoWorker(KvWorker):
    def __init__(self, client: Any, collection: Any) -> None:
        self._client = client
        self._collection = collection

    def get(self, key: str) -> Optional[bytes]:
        doc = self._collection.find_one({"_id": key})
        if doc is None:
            return None
        return bytes(doc["v"])

    def put(self, key: str, value: bytes) -> None:
        result = self._collection.replace_one({"_id": key}, {"_id": key, "v": value}, upsert=True)
        if not getattr(result, "acknowledged", False):
            raise ExecutionError("mongodb: replace_one was not acknowledged")

    def delete(self, key: str) -> None:
        result = self._collection.delete_one({"_id": key})
        if not getattr(result, "acknowledged", False):
            raise ExecutionError("mongodb: delete_one was not acknowledged")

    def close(self) -> None:
        self._client.close()


class MongoAdapter(KvAdapter):
    engine = "mongodb"
    supports_storage_reopen = False

    def __init__(
        self,
        *,
        host: Optional[str],
        port: Optional[int],
        database: str,
        collection: str,
        disposable: bool,
        transport_mode: str = "tcp",
        durability_mode: str = "journaled",
        username: Optional[str] = None,
        password_env: Optional[str] = None,
        ca_file: Optional[str] = None,
        timeout_seconds: float = 15.0,
        cleanup: bool = True,
        _driver: Optional[Any] = None,
    ) -> None:
        super().__init__(
            durability_mode=durability_mode,
            transport_mode=transport_mode,
            disposable=disposable,
            cleanup=cleanup,
        )
        self.host = host
        self.port = port
        self.database = database
        self.collection = collection
        self.username = username
        self.password_env = password_env
        self.ca_file = ca_file
        self.timeout_seconds = timeout_seconds
        self._driver_override = _driver
        self._driver: Optional[Any] = None
        self._round_collection: Optional[str] = None
        self._server_version: Optional[str] = None
        self._observed: Dict[str, object] = {}

    def validate_isolation(self) -> None:
        require_disposable_opt_in(self.disposable, engine=self.engine)
        validate_endpoint(self.host, self.port, engine=self.engine)
        validate_mongo_target(database=self.database, collection=self.collection)
        if self.transport_mode not in ("tcp", "tls"):
            raise ConfigurationError(
                f"mongodb: unsupported transport_mode {self.transport_mode!r}; choose 'tcp' or 'tls'"
            )
        if self.durability_mode not in MONGO_DURABILITY_PROFILES:
            raise ConfigurationError(
                f"mongodb: unsupported durability_mode {self.durability_mode!r}; "
                f"choose from {sorted(MONGO_DURABILITY_PROFILES)}"
            )

    def _load_driver(self) -> Any:
        if self._driver_override is not None:
            return self._driver_override
        try:
            import pymongo  # type: ignore[import-not-found]
            return pymongo
        except ModuleNotFoundError as exc:
            raise MissingDependencyError(
                "mongodb: optional driver 'pymongo' is not installed "
                "(see scripts/benchmark-requirements.txt)"
            ) from exc

    def _write_concern(self, driver: Any) -> Any:
        profile = MONGO_DURABILITY_PROFILES[self.durability_mode]
        wc_cls = getattr(driver, "WriteConcern", None)
        if wc_cls is None:
            from pymongo.write_concern import WriteConcern as wc_cls  # type: ignore[import-not-found]
        return wc_cls(w=profile["w"], j=profile["j"], wtimeout=int(self.timeout_seconds * 1000))

    def _connect(self) -> Any:
        driver = self._load_driver()
        self._driver = driver
        password = read_secret_from_env(
            self.password_env, engine=self.engine, label="password", required=False
        )
        timeout_ms = max(1000, int(self.timeout_seconds * 1000))
        kwargs: Dict[str, Any] = {
            "host": self.host,
            "port": self.port,
            "retryWrites": False,
            "retryReads": False,
            "serverSelectionTimeoutMS": min(timeout_ms, 10000),
            "connectTimeoutMS": min(timeout_ms, 10000),
            "socketTimeoutMS": timeout_ms,
        }
        if self.username:
            kwargs["username"] = self.username
        if password is not None:
            kwargs["password"] = password
        if self.transport_mode == "tls":
            kwargs["tls"] = True
            if self.ca_file:
                kwargs["tlsCAFile"] = self.ca_file
        client = driver.MongoClient(**kwargs)
        options = getattr(client, "options", None)
        if options is not None:
            if getattr(options, "retry_writes", None) is not False:
                client.close()
                raise ConfigurationError("mongodb: retryWrites must be disabled")
            if getattr(options, "retry_reads", None) is not False:
                client.close()
                raise ConfigurationError("mongodb: retryReads must be disabled")
        return client

    def prepare_round(self, round_index: int) -> None:
        self.validate_isolation()
        self._round_collection = _round_sql_ident(
            self.collection, round_index, engine=self.engine, label="collection"
        )
        client = self._connect()
        try:
            client.admin.command("ping")
            info = client.server_info()
            self._server_version = str(info.get("version", "unknown"))
            wc = self._write_concern(self._driver)
            coll = client[self.database].get_collection(self._round_collection, write_concern=wc)
            if coll.count_documents({}, limit=1) != 0:
                raise IsolationError(
                    f"mongodb: disposable collection {self.database}.{self._round_collection} is not empty"
                )
            self._observed = {
                "write_concern": dict(getattr(wc, "document", {})),
                "retry_writes": False,
                "retry_reads": False,
            }
        finally:
            client.close()

    def open_worker(self, client_id: int) -> KvWorker:
        if self._round_collection is None:
            raise ExecutionError("mongodb: prepare_round must be called before open_worker")
        client = self._connect()
        try:
            wc = self._write_concern(self._driver)
            coll = client[self.database].get_collection(self._round_collection, write_concern=wc)
        except BaseException:
            client.close()
            raise
        return _MongoWorker(client, coll)

    def open_verifier(self) -> KvWorker:
        return self.open_worker(-1)

    def cleanup_round(self, round_index: int) -> bool:
        if not self.cleanup:
            return False
        coll_name = _round_sql_ident(
            self.collection, round_index, engine=self.engine, label="collection"
        )
        client = self._connect()
        try:
            client[self.database].drop_collection(coll_name)
        finally:
            client.close()
        return True

    def engine_profile(self) -> Dict[str, object]:
        kind, encrypted = _transport_kind(self.transport_mode, self.host, None)
        profile = MONGO_DURABILITY_PROFILES[self.durability_mode]
        return {
            "engine": self.engine,
            "engine_version": self._server_version or "unknown",
            "driver": "pymongo",
            "driver_version": getattr(self._driver, "__version__", "unknown") if self._driver else "unknown",
            "transport": {
                "kind": kind,
                "encrypted": encrypted,
                "connection_mode": "persistent_per_client",
                "details": {
                    "retry_writes": False,
                    "retry_reads": False,
                },
            },
            "durability": {
                "mode": self.durability_mode,
                "durable_per_write": bool(profile["durable_per_write"]),
                "requested": {"w": profile["w"], "j": profile["j"]},
                "observed": dict(self._observed),
            },
        }

    def isolation_metadata(self) -> Dict[str, object]:
        return {
            "disposable": self.disposable,
            "database": self.database,
            "collection": self._round_collection or self.collection,
            "auth_configured": bool(self.password_env),
            "preflight_empty_verified": True,
        }
