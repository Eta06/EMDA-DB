#!/usr/bin/env python3.15
"""ABBA microbenchmark of one, two and three parameterized economy_sql point reads.

Compares two explicit `emda-server` binaries (baseline and candidate) in balanced
ABBA order on disposable temporary `economy_sql` stores using 1 persistent SDK
client per fresh server process, verifying every response and respecting the
server's per-session request cap.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import platform
import random
import secrets
import ssl
import statistics
import sys
import tempfile
import time
from typing import Any

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import upgrade_drill as drill  # noqa: E402

if sys.platform == "darwin":
    from scripts.benchmarks.macos_process_resources import ProcessResources  # noqa: E402
else:
    ProcessResources = None  # type: ignore[assignment]


PROJECT_ID = "economy-sql"
MIN_ROWS = 256
MAX_ROWS = 512
DEFAULT_ROWS = 384
DEFAULT_REQUESTS = 5000
DEFAULT_WARMUP = 128
DEFAULT_CYCLES = 1
DEFAULT_SEED = 20261213

ECONOMY_BYTES = 32 * 1024 * 1024
DATA_LOG_BYTES = 8 * 1024 * 1024
SQL_LOG_BYTES = 2 * 1024 * 1024
INSERT_BATCH_SIZE = 32  # economy_sql_limits().max_insert_rows

DDL = (
    "CREATE TABLE points ("
    "id INTEGER PRIMARY KEY, "
    "bucket INTEGER NOT NULL, "
    "tag VARCHAR(64) NOT NULL, "
    "payload VARCHAR(128) NOT NULL, "
    "score INTEGER NOT NULL)"
)

MODES = ("repeated", "alternating", "rotating_three")

REPEATED_SPEC = {
    "statement": "SELECT id, bucket, tag, payload FROM points WHERE id = ?",
    "columns": ["id", "bucket", "tag", "payload"],
}

ALTERNATING_SPECS = (
    {
        "statement": "SELECT id, bucket, tag, score FROM points WHERE id = ? AND bucket = ?",
        "columns": ["id", "bucket", "tag", "score"],
    },
    {
        "statement": "SELECT id, tag, payload, score FROM points WHERE id = ? AND score >= ?",
        "columns": ["id", "tag", "payload", "score"],
    },
)


class PersistentSession:
    """Single persistent SDK client that cleanly rotates sessions at the server cap."""

    def __init__(self, sdk: Any, client: Any) -> None:
        self._client = client
        self._session_cap = int(getattr(sdk, "_MAX_SESSION_REQUESTS", 8192))
        self._session: Any = None
        self._remaining = 0
        self.opens = 0
        self.rotations = 0

    @property
    def session_cap(self) -> int:
        return self._session_cap

    def _ensure_session(self) -> Any:
        if self._session is None or self._remaining <= 0:
            if self._session is not None:
                self._session.close()
                self._session = None
            if self.opens > 0:
                self.rotations += 1
            self._session = self._client.open_session()
            self._remaining = self._session_cap
            self.opens += 1
        return self._session

    def sql(self, statement: str, params: list[Any]) -> dict[str, Any]:
        session = self._ensure_session()
        try:
            result = session.sql(statement, params)
        except BaseException:
            self.close()
            raise
        self._after_request(session)
        return result

    def sql_read(self, statement: str, params: list[Any]) -> dict[str, Any]:
        session = self._ensure_session()
        try:
            result = session.sql_read(statement, params)
        except BaseException:
            self.close()
            raise
        self._after_request(session)
        return result

    def _after_request(self, session: Any) -> None:
        self._remaining -= 1
        sdk_remaining = getattr(session, "_remaining_requests", None)
        if sdk_remaining is not None and sdk_remaining != self._remaining:
            raise AssertionError(
                f"Session cap tracking drift: local={self._remaining}, sdk={sdk_remaining}"
            )
        if self._remaining <= 0:
            session.close()
            self._session = None

    def close(self) -> None:
        if self._session is not None:
            self._session.close()
            self._session = None
        self._remaining = 0


def build_dataset(rows: int, seed: int) -> list[dict[str, Any]]:
    """Generate a deterministic dataset of `rows` rows with non-index INTEGER PKs."""
    dataset: list[dict[str, Any]] = []
    for idx in range(rows):
        pk = 1000 + idx * 13
        bucket = (idx * 7 + 3) % 16
        tag = f"tag-{idx:04d}-{(idx * 31) % 97:02d}"
        payload = hashlib.sha256(f"{seed}:{pk}".encode("ascii")).hexdigest()
        score = (idx * 1009 + seed) % 10000
        dataset.append(
            {
                "id": pk,
                "bucket": bucket,
                "tag": tag,
                "payload": payload,
                "score": score,
            }
        )
    return dataset


def build_schedule(rows: int, count: int, seed: int, salt: str) -> list[int]:
    """Generate a deterministic sequence of row indices for matched cell access."""
    rng = random.Random(f"{seed}:{rows}:{salt}")
    return [rng.randrange(rows) for _ in range(count)]


def query_for_step(
    mode: str, step_idx: int, row: dict[str, Any]
) -> tuple[str, list[Any], list[str], list[Any]]:
    """Return `(statement, params, expected_columns, expected_row)` for one step."""
    if mode == "rotating_three":
        # Exceed a two-entry syntax cache. Each query recurs after two others.
        slot = step_idx % 3
        mode = "repeated" if slot == 0 else "alternating"
        step_idx = slot - 1
    if mode == "repeated":
        return (
            REPEATED_SPEC["statement"],
            [row["id"]],
            REPEATED_SPEC["columns"],
            [row["id"], row["bucket"], row["tag"], row["payload"]],
        )
    if mode == "alternating":
        if step_idx % 2 == 0:
            spec = ALTERNATING_SPECS[0]
            return (
                spec["statement"],
                [row["id"], row["bucket"]],
                spec["columns"],
                [row["id"], row["bucket"], row["tag"], row["score"]],
            )
        spec = ALTERNATING_SPECS[1]
        return (
            spec["statement"],
            [row["id"], row["score"]],
            spec["columns"],
            [row["id"], row["tag"], row["payload"], row["score"]],
        )
    raise ValueError(f"Unsupported mode: {mode!r}")


def verify_sql_read(
    result: Any,
    expected_columns: list[str],
    expected_row: list[Any],
    *,
    context: str,
) -> None:
    """Assert exact columns and single-row values for a `sql_read` response."""
    if not isinstance(result, dict):
        raise AssertionError(f"{context}: expected dict response, got {result!r}")
    columns = result.get("columns")
    rows = result.get("rows")
    # Python equality alone accepts True for 1 and 1.0 for INTEGER 1.
    if (columns != expected_columns or rows != [expected_row]
            or any(type(actual) is not type(expected)
                   for actual, expected in zip(rows[0], expected_row))):
        raise AssertionError(
            f"{context}: response mismatch: got columns={columns!r} rows={rows!r}, "
            f"expected columns={expected_columns!r} rows={[expected_row]!r}"
        )


def seed_and_preflight(
    persistent: PersistentSession,
    dataset: list[dict[str, Any]],
) -> None:
    """Create table, batch-insert all rows, and verify every seeded row via `sql_read`."""
    ddl_result = persistent.sql(DDL, [])
    if ddl_result != {"status": "table_created"}:
        raise AssertionError(f"Unexpected DDL response: {ddl_result!r}")

    row_placeholders = "(?, ?, ?, ?, ?)"
    for offset in range(0, len(dataset), INSERT_BATCH_SIZE):
        batch = dataset[offset : offset + INSERT_BATCH_SIZE]
        sql = "INSERT INTO points VALUES " + ", ".join([row_placeholders] * len(batch))
        params: list[Any] = []
        for row in batch:
            params.extend(
                [row["id"], row["bucket"], row["tag"], row["payload"], row["score"]]
            )
        res = persistent.sql(sql, params)
        if res != {"status": "inserted", "rows": len(batch)}:
            raise AssertionError(f"Unexpected insert response at {offset}: {res!r}")

    for idx, row in enumerate(dataset):
        stmt, params, expected_cols, expected_row = query_for_step("repeated", idx, row)
        res = persistent.sql_read(stmt, params)
        verify_sql_read(
            res, expected_cols, expected_row, context=f"preflight row={row['id']}"
        )


def cpu_delta(
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    wall_seconds: float,
    requests: int,
) -> dict[str, Any] | None:
    if before is None or after is None:
        return None
    user_ms = (after["user_ns"] - before["user_ns"]) / 1e6
    system_ms = (after["system_ns"] - before["system_ns"]) / 1e6
    total_ms = user_ms + system_ms
    return {
        "user_ms": round(user_ms, 3),
        "system_ms": round(system_ms, 3),
        "total_ms": round(total_ms, 3),
        "cores_used": round((total_ms / 1000.0) / wall_seconds, 4)
        if wall_seconds > 0
        else None,
        "ms_per_1k_req": round(total_ms * 1000.0 / requests, 3) if requests > 0 else None,
        "resident_bytes": after["resident_sum_bytes"],
        "physical_footprint_bytes": after["physical_footprint_sum_bytes"],
    }


def percentile_us(sorted_ns: list[int], pct: int) -> float:
    idx = max(0, (pct * len(sorted_ns) - 1) // 100)
    return sorted_ns[idx] / 1000.0


def measure_cell(
    persistent: PersistentSession,
    server_pid: int,
    proc_res: Any,
    dataset: list[dict[str, Any]],
    warmup_schedule: list[int],
    measure_schedule: list[int],
    mode: str,
) -> dict[str, Any]:
    """Run warmup and measured requests for one cell, verifying every single response."""
    for step_idx, row_idx in enumerate(warmup_schedule):
        stmt, params, expected_cols, expected_row = query_for_step(
            mode, step_idx, dataset[row_idx]
        )
        res = persistent.sql_read(stmt, params)
        verify_sql_read(
            res, expected_cols, expected_row, context=f"{mode} warmup step={step_idx}"
        )

    opens_before = persistent.opens
    rotations_before = persistent.rotations
    cpu_before = proc_res.snapshot(server_pid) if proc_res is not None else None
    latencies_ns: list[int] = []

    wall_start = time.perf_counter_ns()
    for step_idx, row_idx in enumerate(measure_schedule):
        stmt, params, expected_cols, expected_row = query_for_step(
            mode, step_idx, dataset[row_idx]
        )
        t0 = time.perf_counter_ns()
        res = persistent.sql_read(stmt, params)
        dt = time.perf_counter_ns() - t0
        verify_sql_read(
            res, expected_cols, expected_row, context=f"{mode} step={step_idx}"
        )
        latencies_ns.append(dt)
    wall_ns = time.perf_counter_ns() - wall_start

    cpu_after = proc_res.snapshot(server_pid) if proc_res is not None else None

    wall_seconds = wall_ns / 1e9
    count = len(latencies_ns)
    latencies_ns.sort()
    return {
        "mode": mode,
        "requests": count,
        "verified": count,
        "mismatches": 0,
        "warmup": len(warmup_schedule),
        "wall_seconds": round(wall_seconds, 6),
        "throughput_rps": round(count / wall_seconds, 2) if wall_seconds > 0 else 0.0,
        "latency_us": {
            "min": round(latencies_ns[0] / 1000.0, 2),
            "p50": round(statistics.median(latencies_ns) / 1000.0, 2),
            "mean": round((sum(latencies_ns) / count) / 1000.0, 2),
            "p99": round(percentile_us(latencies_ns, 99), 2),
            "max": round(latencies_ns[-1] / 1000.0, 2),
        },
        "session_opens_in_cell": persistent.opens - opens_before,
        "session_rotations_in_cell": persistent.rotations - rotations_before,
        "server_cpu": cpu_delta(cpu_before, cpu_after, wall_seconds, count),
    }


def run_trial(
    *,
    trial_idx: int,
    arm: str,
    binary: Path,
    sdk: Any,
    dataset: list[dict[str, Any]],
    warmup_schedule: list[int],
    measure_schedule: list[int],
    proc_res: Any,
) -> dict[str, Any]:
    """Run one fresh-server, fresh-store trial for a single arm with 1 persistent client."""
    recorder: list[drill.CommandRecord] = []
    with (
        tempfile.TemporaryDirectory(prefix=f"emda-sql-point-t{trial_idx}-{arm}-") as tmp,
        ExitStack() as stack,
    ):
        root = Path(tmp)
        drill.make_private_dir(root)
        tls_cert, tls_key = drill.generate_self_signed_tls(root / "tls", recorder)
        data_root = drill.make_private_dir(root / "data")
        token = secrets.token_hex(32)

        spec = drill.build_project_spec(
            PROJECT_ID,
            token,
            economy_bytes=ECONOMY_BYTES,
            data_log_bytes=DATA_LOG_BYTES,
            sql_log_bytes=SQL_LOG_BYTES,
        )
        spec["max_live_keys_per_store"] = max(4096, len(dataset) * 4)
        spec["economy_sql"] = True

        config_path = drill.write_server_config(
            root / "config.json",
            data_root=data_root,
            tls_cert=tls_cert,
            tls_key=tls_key,
            projects=[spec],
        )

        label = f"trial-{trial_idx}-{arm}"
        process, port = drill.start_server(stack, binary, config_path, label, recorder)

        client = drill.make_client(
            sdk,
            port=port,
            project=PROJECT_ID,
            token=token,
            ca_file=tls_cert,
        )
        persistent = PersistentSession(sdk, client)
        stack.callback(persistent.close)

        seed_and_preflight(persistent, dataset)
        cells: dict[str, dict[str, Any]] = {}
        for mode in MODES:
            cells[mode] = measure_cell(
                persistent,
                process.pid,
                proc_res,
                dataset,
                warmup_schedule,
                measure_schedule,
                mode,
            )

        return {
            "trial": trial_idx,
            "arm": arm,
            "binary": str(binary),
            "total_session_opens": persistent.opens,
            "total_session_rotations": persistent.rotations,
            "cells": cells,
        }


def _stat_summary(values: list[float]) -> dict[str, float]:
    return {
        "median": round(statistics.median(values), 3),
        "mean": round(statistics.mean(values), 3),
        "min": round(min(values), 3),
        "max": round(max(values), 3),
    }


def summarize_arms(trials: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per-arm statistics across trials for each cell."""
    summary: dict[str, Any] = {}
    for arm in ("baseline", "candidate"):
        arm_trials = [t for t in trials if t["arm"] == arm]
        arm_cells: dict[str, Any] = {}
        for mode in MODES:
            cells = [t["cells"][mode] for t in arm_trials]
            entry: dict[str, Any] = {
                "trials": len(cells),
                "verified_total": sum(c["verified"] for c in cells),
                "mismatches_total": sum(c["mismatches"] for c in cells),
                "throughput_rps": _stat_summary([c["throughput_rps"] for c in cells]),
                "p50_us": _stat_summary([c["latency_us"]["p50"] for c in cells]),
                "p99_us": _stat_summary([c["latency_us"]["p99"] for c in cells]),
                "session_rotations_total": sum(
                    c["session_rotations_in_cell"] for c in cells
                ),
            }
            cpus = [c["server_cpu"] for c in cells if c["server_cpu"] is not None]
            if len(cpus) == len(cells) and cpus:
                entry["server_cpu_total_ms"] = _stat_summary(
                    [c["total_ms"] for c in cpus]
                )
                entry["server_cpu_ms_per_1k_req"] = _stat_summary(
                    [c["ms_per_1k_req"] for c in cpus if c["ms_per_1k_req"] is not None]
                )
            arm_cells[mode] = entry
        summary[arm] = arm_cells
    return summary


def _ratio_delta(cand: float, base: float) -> dict[str, float] | None:
    if base <= 0:
        return None
    return {
        "ratio": round(cand / base, 4),
        "delta_pct": round((cand - base) / base * 100.0, 2),
    }


def compare_arms(summary: dict[str, Any]) -> dict[str, Any]:
    """Compare candidate median metrics against baseline median metrics per cell."""
    comparison: dict[str, Any] = {}
    for mode in MODES:
        base = summary["baseline"][mode]
        cand = summary["candidate"][mode]
        entry: dict[str, Any] = {
            "throughput_rps": _ratio_delta(
                cand["throughput_rps"]["median"], base["throughput_rps"]["median"]
            ),
            "p50_us": _ratio_delta(
                cand["p50_us"]["median"], base["p50_us"]["median"]
            ),
            "p99_us": _ratio_delta(
                cand["p99_us"]["median"], base["p99_us"]["median"]
            ),
        }
        if "server_cpu_ms_per_1k_req" in base and "server_cpu_ms_per_1k_req" in cand:
            entry["server_cpu_ms_per_1k_req"] = _ratio_delta(
                cand["server_cpu_ms_per_1k_req"]["median"],
                base["server_cpu_ms_per_1k_req"]["median"],
            )
        comparison[mode] = entry
    return comparison


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "baseline",
        type=Path,
        help="Explicit path to baseline emda-server binary.",
    )
    parser.add_argument(
        "candidate",
        type=Path,
        help="Explicit path to candidate emda-server binary.",
    )
    parser.add_argument(
        "--rows",
        type=int,
        default=DEFAULT_ROWS,
        help=f"Number of table rows ({MIN_ROWS}..{MAX_ROWS}, default: {DEFAULT_ROWS}).",
    )
    parser.add_argument(
        "--requests",
        type=int,
        default=DEFAULT_REQUESTS,
        help=f"Measured sql_read requests per cell (default: {DEFAULT_REQUESTS}).",
    )
    parser.add_argument(
        "--warmup",
        type=int,
        default=DEFAULT_WARMUP,
        help=f"Warmup sql_read requests before each cell (default: {DEFAULT_WARMUP}).",
    )
    parser.add_argument(
        "--cycles",
        type=int,
        default=DEFAULT_CYCLES,
        help=f"Balanced ABBA cycles (4 trials per cycle, default: {DEFAULT_CYCLES}).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help=f"Deterministic PRNG seed (default: {DEFAULT_SEED}).",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Optional path to also write the JSON report.",
    )
    args = parser.parse_args(argv)
    if not MIN_ROWS <= args.rows <= MAX_ROWS:
        parser.error(f"--rows must be between {MIN_ROWS} and {MAX_ROWS}")
    if args.requests < 1:
        parser.error("--requests must be >= 1")
    if args.warmup < 0:
        parser.error("--warmup must be >= 0")
    if args.cycles < 1:
        parser.error("--cycles must be >= 1")
    return args


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            h.update(chunk)
    return h.hexdigest()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    tls_ok, tls_info = drill.check_hybrid_tls_support()
    if not tls_ok:
        raise RuntimeError(tls_info)

    baseline = args.baseline.resolve(strict=True)
    candidate = args.candidate.resolve(strict=True)
    for label, path in (("baseline", baseline), ("candidate", candidate)):
        if not path.is_file():
            raise FileNotFoundError(f"{label} binary is not a regular file: {path}")

    sdk = drill.load_sdk(ROOT)
    sdk_path = Path(sdk.__file__).resolve()
    proc_res = ProcessResources() if ProcessResources is not None else None

    dataset = build_dataset(args.rows, args.seed)
    warmup_schedule = build_schedule(args.rows, args.warmup, args.seed, "warmup")
    measure_schedule = build_schedule(args.rows, args.requests, args.seed, "measure")

    trial_arms = ["baseline", "candidate", "candidate", "baseline"] * args.cycles
    binaries = {"baseline": baseline, "candidate": candidate}

    trials: list[dict[str, Any]] = []
    for trial_idx, arm in enumerate(trial_arms):
        trials.append(
            run_trial(
                trial_idx=trial_idx,
                arm=arm,
                binary=binaries[arm],
                sdk=sdk,
                dataset=dataset,
                warmup_schedule=warmup_schedule,
                measure_schedule=measure_schedule,
                proc_res=proc_res,
            )
        )

    summary = summarize_arms(trials)
    comparison = compare_arms(summary)

    report = {
        "inputs": {
            "baseline": {
                "given": str(args.baseline),
                "resolved": str(baseline),
                "sha256": _sha256(baseline),
            },
            "candidate": {
                "given": str(args.candidate),
                "resolved": str(candidate),
                "sha256": _sha256(candidate),
            },
            "sdk": {
                "path": str(sdk_path),
                "sha256": _sha256(sdk_path),
                "max_session_requests": int(getattr(sdk, "_MAX_SESSION_REQUESTS", 8192)),
            },
            "rows": args.rows,
            "requests_per_cell": args.requests,
            "warmup_per_cell": args.warmup,
            "abba_cycles": args.cycles,
            "trial_order": trial_arms,
            "seed": args.seed,
            "economy_config": {
                "economy_data_bytes": ECONOMY_BYTES,
                "data_log_bytes": DATA_LOG_BYTES,
                "sql_log_bytes": SQL_LOG_BYTES,
                "max_live_keys_per_store": max(4096, args.rows * 4),
                "economy_sql": True,
            },
            "schema": DDL,
            "queries": {
                "repeated": REPEATED_SPEC,
                "alternating": list(ALTERNATING_SPECS),
                "rotating_three": [REPEATED_SPEC, *ALTERNATING_SPECS],
            },
        },
        "environment": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "python_executable": sys.executable,
            "openssl": tls_info,
            "server_cpu_supported": proc_res is not None,
        },
        "trials": trials,
        "summary": summary,
        "candidate_vs_baseline": comparison,
    }

    output = json.dumps(report, indent=2, ensure_ascii=False)
    print(output)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(output + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
