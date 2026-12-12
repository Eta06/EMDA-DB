"""CLI entry point for the KV competitor benchmark harness."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Dict, List, Optional, Sequence

from .adapters import (
    EmdaAdapter,
    KvAdapter,
    MongoAdapter,
    PostgresAdapter,
    RedisAdapter,
    SqliteAdapter,
)
from .errors import (
    ConfigurationError,
    CorrectnessError,
    HarnessError,
    IsolationError,
    MissingDependencyError,
)
from .runner import run_benchmark
from .stats import SCHEMA_VERSION, collect_host_metadata, read_repo_version
from .workload import (
    OpWeights,
    PRESET_WEIGHTS,
    ReferenceModel,
    WorkloadSpec,
    generate_workload,
)


def _add_workload_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--workload",
        choices=sorted(PRESET_WEIGHTS),
        default="balanced",
        help="Workload preset name (default: balanced)",
    )
    parser.add_argument("--seed", type=int, default=20261212, help="Deterministic PRNG seed")
    parser.add_argument("--clients", type=int, default=1, help="Number of concurrent clients (1 or N)")
    parser.add_argument(
        "--preload-keys-per-client",
        type=int,
        default=50,
        help="Keys inserted per client before the timed window",
    )
    parser.add_argument(
        "--ops-per-client",
        type=int,
        default=200,
        help="Timed operations executed per client",
    )
    parser.add_argument("--hot-set", action="store_true", help="Direct 90%% of read hits and overwrites to the first 10%% of live slots")
    parser.add_argument("--value-bytes", type=int, default=128, help="Binary payload size in bytes")
    parser.add_argument(
        "--miss-ratio",
        type=float,
        default=0.2,
        help="Fraction of GET operations targeting absent/deleted keys",
    )
    parser.add_argument(
        "--weights",
        help="Optional custom weights as get,insert,overwrite,delete (overrides --workload weights)",
    )


def _parse_weights(args: argparse.Namespace) -> OpWeights:
    if not args.weights:
        return PRESET_WEIGHTS[args.workload]
    parts = [part.strip() for part in args.weights.split(",")]
    if len(parts) != 4:
        raise ConfigurationError("--weights must have 4 comma-separated ints: get,insert,overwrite,delete")
    try:
        values = [int(p) for p in parts]
    except ValueError as exc:
        raise ConfigurationError(f"--weights must contain integers: {args.weights!r}") from exc
    return OpWeights(get=values[0], insert=values[1], overwrite=values[2], delete=values[3])


def _spec_from_args(args: argparse.Namespace) -> WorkloadSpec:
    weights = _parse_weights(args)
    name = "custom" if args.weights else args.workload
    return WorkloadSpec(
        name=name,
        seed=args.seed,
        clients=args.clients,
        preload_keys_per_client=args.preload_keys_per_client,
        ops_per_client=args.ops_per_client,
        value_bytes=args.value_bytes,
        weights=weights,
        miss_ratio=args.miss_ratio,
        hot_set=args.hot_set,
    )


def _build_adapter(args: argparse.Namespace) -> KvAdapter:
    disposable = bool(args.disposable_target)
    cleanup = not bool(args.keep_fixture)
    engine = args.engine

    if engine == "sqlite":
        if not args.db_dir:
            raise IsolationError("sqlite: --db-dir is required")
        return SqliteAdapter(
            db_dir=Path(args.db_dir),
            disposable=disposable,
            durability_mode=args.durability or "wal_full",
            transport_mode=args.transport or "embedded",
            busy_timeout_ms=args.sqlite_busy_timeout_ms,
            cleanup=cleanup,
        )

    if engine == "emda":
        return EmdaAdapter(
            host=args.host,
            port=args.port,
            server_name=args.server_name or "",
            ca_file=args.ca_file or "",
            project=args.project or "",
            credential=args.credential or "",
            token_env=args.token_env or "",
            key_prefix=args.key_prefix or "",
            disposable=disposable,
            transport_mode=args.transport or "tls_session",
            durability_mode=args.durability or "durable",
            timeout_seconds=args.timeout_seconds,
            kv_layout=args.kv_layout,
            cleanup=cleanup,
        )

    if engine == "redis":
        return RedisAdapter(
            host=args.host,
            port=args.port,
            unix_socket=args.unix_socket,
            db=args.redis_db,
            key_prefix=args.key_prefix or "",
            disposable=disposable,
            transport_mode=args.transport or ("unix" if args.unix_socket else "tcp"),
            durability_mode=args.durability or "aof_always",
            password_env=args.password_env,
            ca_file=args.ca_file,
            timeout_seconds=args.timeout_seconds,
            cleanup=cleanup,
        )

    if engine == "postgres":
        return PostgresAdapter(
            host=args.host,
            port=args.port,
            unix_socket=args.unix_socket,
            database=args.database or "",
            user=args.user or "",
            table=args.table or "",
            disposable=disposable,
            password_env=args.password_env,
            transport_mode=args.transport or ("unix" if args.unix_socket else "tcp"),
            sslmode=args.pg_sslmode,
            durability_mode=args.durability or "durable",
            timeout_seconds=args.timeout_seconds,
            cleanup=cleanup,
        )

    if engine == "mongodb":
        return MongoAdapter(
            host=args.host,
            port=args.port,
            database=args.database or "",
            collection=args.collection or "",
            disposable=disposable,
            transport_mode=args.transport or "tcp",
            durability_mode=args.durability or "journaled",
            username=args.user,
            password_env=args.password_env,
            ca_file=args.ca_file,
            timeout_seconds=args.timeout_seconds,
            cleanup=cleanup,
        )

    raise ConfigurationError(f"unsupported engine {engine!r}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kv_competitors",
        description="Reproducible apples-to-apples KV benchmark harness.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    plan_cmd = sub.add_parser(
        "plan",
        help="Generate and inspect a deterministic workload plan & oracle digest offline.",
    )
    _add_workload_args(plan_cmd)

    run_cmd = sub.add_parser(
        "run",
        help="Run a benchmark against an explicitly disposable fixture target.",
    )
    run_cmd.add_argument(
        "--engine",
        required=True,
        choices=("sqlite", "emda", "redis", "postgres", "mongodb"),
    )
    run_cmd.add_argument(
        "--disposable-target",
        action="store_true",
        help="Required opt-in confirming the target is strictly disposable.",
    )
    run_cmd.add_argument("--durability", help="Engine durability profile")
    run_cmd.add_argument("--transport", help="Engine transport profile")
    run_cmd.add_argument("--rounds", type=int, default=1, help="Number of repeatable rounds")
    run_cmd.add_argument("--preload-timeout-seconds", type=int, default=60,
                         help="Time allowed to reach the timed-phase barrier (default 60)")
    run_cmd.add_argument("--timeout-seconds", type=float, default=15.0)
    run_cmd.add_argument("--keep-fixture", action="store_true", help="Do not clean up disposable fixture after round")
    run_cmd.add_argument("--no-verify-final", action="store_true", help="Skip post-run full state read-back")
    run_cmd.add_argument("--no-verify-reopen", action="store_true", help="Skip storage reopen verification")
    run_cmd.add_argument("--output", type=Path, help="Optional path to write JSON report")

    # Target parameters (no ambient network defaults)
    run_cmd.add_argument("--db-dir", help="SQLite disposable directory (path must contain kvbench_disposable_)")
    run_cmd.add_argument("--sqlite-busy-timeout-ms", type=int, default=30000)
    run_cmd.add_argument("--host", help="Explicit target host (required for network engines)")
    run_cmd.add_argument("--port", type=int, help="Explicit target port (required for network engines)")
    run_cmd.add_argument("--unix-socket", help="Explicit Unix socket path (Redis/PostgreSQL)")
    run_cmd.add_argument("--key-prefix", help="Disposable key prefix (kvbench_disposable_<id>:) for EMDA/Redis")
    run_cmd.add_argument("--redis-db", type=int, default=0)
    run_cmd.add_argument("--database", help="Explicit database name (PostgreSQL/MongoDB)")
    run_cmd.add_argument("--table", help="Disposable PostgreSQL table name (kvbench_disposable_<id>)")
    run_cmd.add_argument("--collection", help="Disposable MongoDB collection name (kvbench_disposable_<id>)")
    run_cmd.add_argument("--user", help="Explicit user name (PostgreSQL/MongoDB)")
    run_cmd.add_argument("--password-env", help="Env var name holding target password (never logged)")
    run_cmd.add_argument("--pg-sslmode", help="Explicit PostgreSQL sslmode override")
    run_cmd.add_argument("--server-name", help="EMDA TLS server_name")
    run_cmd.add_argument("--ca-file", help="TLS CA certificate file path (EMDA/Redis/MongoDB)")
    run_cmd.add_argument("--project", help="Disposable EMDA project name (kvbench-disposable-<id>)")
    run_cmd.add_argument("--credential", help="EMDA credential ID")
    run_cmd.add_argument("--token-env", help="Env var name holding EMDA token (never logged)")
    run_cmd.add_argument("--kv-layout", help="Optional EMDA kv_layout")
    _add_workload_args(run_cmd)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        spec = _spec_from_args(args)
        if args.command == "plan":
            plan = generate_workload(spec)
            oracle = ReferenceModel.compile(plan)
            payload: Dict[str, object] = {
                "schema_version": SCHEMA_VERSION,
                "host": collect_host_metadata(),
                "repo_version": read_repo_version(),
                "workload": spec.to_dict(),
                "digest_sha256": plan.digest_sha256,
                "preload_total_ops": oracle.preload_count,
                "timed_total_ops": spec.clients * spec.ops_per_client,
                "timed_op_counts": dict(plan.op_counts),
                "timed_get_hits": oracle.timed_get_hits,
                "timed_get_misses": oracle.timed_get_misses,
                "expected_final_live_keys": len(oracle.final_live),
                "expected_final_deleted_keys": len(oracle.final_deleted),
            }
            print(json.dumps(payload, indent=2, sort_keys=True))
            return 0

        if not 1 <= args.preload_timeout_seconds <= 86400:
            raise ConfigurationError("preload timeout must be between 1 and 86400 seconds")
        adapter = _build_adapter(args)
        report = run_benchmark(
            adapter,
            spec,
            rounds=args.rounds,
            barrier_timeout_seconds=args.preload_timeout_seconds,
            verify_final=not args.no_verify_final,
            verify_reopen=not args.no_verify_reopen,
        )
        encoded = json.dumps(report, indent=2, sort_keys=True)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(encoded + "\n", encoding="utf-8")
        print(encoded)
        return 0
    except (IsolationError, ConfigurationError, MissingDependencyError) as exc:
        err = {"status": "error", "error_type": type(exc).__name__, "message": str(exc)}
        print(json.dumps(err, sort_keys=True), file=sys.stderr)
        return 2
    except CorrectnessError as exc:
        err = {"status": "error", "error_type": type(exc).__name__, "message": str(exc)}
        print(json.dumps(err, sort_keys=True), file=sys.stderr)
        return 3
    except (HarnessError, ValueError) as exc:
        err = {"status": "error", "error_type": type(exc).__name__, "message": str(exc)}
        print(json.dumps(err, sort_keys=True), file=sys.stderr)
        return 1
