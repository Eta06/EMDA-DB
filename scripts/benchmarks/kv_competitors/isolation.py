"""Strict isolation and disposable fixture target validation.

Every benchmark run requires explicit disposable opt-in and target-specific
disposable namespaces/paths. No adapter may default to ambient local services
or overwrite existing non-empty state.
"""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import re
from typing import Optional

from .errors import IsolationError

DISPOSABLE_PREFIX = "kvbench_disposable_"
DISPOSABLE_HYPHEN_PREFIX = "kvbench-disposable-"

_KEY_PREFIX_RE = re.compile(r"^kvbench_disposable_[A-Za-z0-9_-]{1,48}:$")
_SQL_IDENT_RE = re.compile(r"^kvbench_disposable_[a-z0-9_]{1,40}$")
_PG_DB_RE = re.compile(r"^[a-zA-Z0-9_-]{1,63}$")
_EMDA_PROJECT_RE = re.compile(
    r"^(?:kvbench-disposable-[a-z0-9-]{1,40}|kvbench_disposable_[a-z0-9_-]{1,40})$"
)

_FORBIDDEN_PG_DBS = frozenset({"postgres", "template0", "template1"})
_FORBIDDEN_MONGO_DBS = frozenset({"admin", "local", "config", "test"})


def require_disposable_opt_in(disposable: bool, *, engine: str) -> None:
    if disposable is not True:
        raise IsolationError(
            f"{engine}: refusing to run without explicit disposable target opt-in "
            "(pass disposable=True / --disposable-target)"
        )


def validate_endpoint(
    host: Optional[str],
    port: Optional[int],
    unix_socket: Optional[str] = None,
    *,
    engine: str,
) -> None:
    if unix_socket is not None:
        if not isinstance(unix_socket, str) or not unix_socket.strip():
            raise IsolationError(f"{engine}: unix_socket must be a non-empty path")
        if host is not None or port is not None:
            raise IsolationError(f"{engine}: specify either host/port or unix_socket, not both")
        return
    if not isinstance(host, str) or not host.strip():
        raise IsolationError(
            f"{engine}: explicit host is required (no ambient default host allowed)"
        )
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise IsolationError(
            f"{engine}: explicit integer port in 1..65535 is required "
            "(no ambient default port allowed)"
        )


def is_loopback_host(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_sqlite_dir(db_dir: Path) -> Path:
    raw = str(db_dir)
    if not raw or raw == ":memory:" or raw.startswith("file:"):
        raise IsolationError("sqlite: db_dir must be a concrete disposable directory path")
    resolved = Path(db_dir).expanduser().resolve(strict=False)
    parts = [resolved.name] + [parent.name for parent in resolved.parents]
    if not any(part.startswith(DISPOSABLE_PREFIX) for part in parts):
        raise IsolationError(
            f"sqlite: db_dir {str(resolved)!r} must reside inside or be named with "
            f"prefix {DISPOSABLE_PREFIX!r}"
        )
    return resolved


def validate_sqlite_path(path: Path, *, allow_existing: bool = False) -> Path:
    raw = str(path)
    if not raw or raw == ":memory:" or raw.startswith("file:"):
        raise IsolationError("sqlite: target must be a concrete disposable file path, not :memory:/URI")
    path = Path(path).expanduser()
    if path.is_symlink():
        raise IsolationError("sqlite: refusing symlink target")
    resolved = path.resolve(strict=False)
    parts = [resolved.name] + [parent.name for parent in resolved.parents]
    if not any(part.startswith(DISPOSABLE_PREFIX) for part in parts):
        raise IsolationError(
            f"sqlite: path {str(resolved)!r} must reside inside or be named with "
            f"prefix {DISPOSABLE_PREFIX!r}"
        )
    if not allow_existing:
        for candidate in (Path(f"{resolved}{suffix}") for suffix in ("", "-wal", "-shm", "-journal")):
            if candidate.is_symlink() or candidate.exists():
                raise IsolationError(
                    f"sqlite: refusing to overwrite pre-existing file {str(candidate)!r}"
                )
    return resolved


def validate_key_prefix(prefix: str, *, engine: str) -> str:
    if not isinstance(prefix, str) or not _KEY_PREFIX_RE.fullmatch(prefix):
        raise IsolationError(
            f"{engine}: key_prefix {prefix!r} must match {_KEY_PREFIX_RE.pattern!r}"
        )
    return prefix


def validate_sql_identifier(name: str, *, engine: str, label: str) -> str:
    if not isinstance(name, str) or not _SQL_IDENT_RE.fullmatch(name):
        raise IsolationError(
            f"{engine}: {label} {name!r} must match {_SQL_IDENT_RE.pattern!r}"
        )
    return name


def validate_postgres_target(*, database: str, table: str) -> None:
    if not isinstance(database, str) or not _PG_DB_RE.fullmatch(database):
        raise IsolationError(f"postgres: invalid database name {database!r}")
    if database.lower() in _FORBIDDEN_PG_DBS:
        raise IsolationError(
            f"postgres: refusing to target system/default database {database!r}"
        )
    validate_sql_identifier(table, engine="postgres", label="table")


def validate_mongo_target(*, database: str, collection: str) -> None:
    if not isinstance(database, str) or database.lower() in _FORBIDDEN_MONGO_DBS:
        raise IsolationError(
            f"mongodb: refusing to target reserved/default database {database!r}"
        )
    validate_sql_identifier(database, engine="mongodb", label="database")
    validate_sql_identifier(collection, engine="mongodb", label="collection")


def validate_emda_target(*, project: str, key_prefix: str) -> None:
    if not isinstance(project, str) or not _EMDA_PROJECT_RE.fullmatch(project):
        raise IsolationError(
            f"emda: project {project!r} must start with {DISPOSABLE_HYPHEN_PREFIX!r} "
            f"or {DISPOSABLE_PREFIX!r}"
        )
    validate_key_prefix(key_prefix, engine="emda")


def read_secret_from_env(
    env_name: Optional[str],
    *,
    engine: str,
    label: str,
    required: bool = False,
) -> Optional[str]:
    """Load an optional/required secret from an explicit environment variable name."""
    if not env_name:
        if required:
            raise IsolationError(
                f"{engine}: {label} requires an explicit environment variable name"
            )
        return None
    if not isinstance(env_name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env_name):
        raise IsolationError(f"{engine}: invalid environment variable name {env_name!r}")
    value = os.environ.get(env_name)
    if not value:
        raise IsolationError(
            f"{engine}: environment variable {env_name!r} for {label} is unset or empty"
        )
    return value
