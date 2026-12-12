"""Reproducible 1/N-client KV benchmark runner with independent correctness verification."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import threading
import time
from typing import Dict, List, Optional, Sequence

from .adapters import KvAdapter, KvWorker
from .errors import CorrectnessError, ExecutionError, HarnessError
from .stats import (
    PERCENTILE_METHOD,
    SCHEMA_VERSION,
    aggregate_rounds,
    collect_host_metadata,
    compute_wall_throughput,
    read_repo_version,
    summarize_latencies_ns,
    utc_now_iso,
)
from .workload import (
    ClientWorkload,
    CompiledOracle,
    OP_TYPES,
    ReferenceModel,
    WorkloadPlan,
    WorkloadSpec,
    generate_workload,
)

LATENCY_CATEGORIES = ("overall", "get", "get_hit", "get_miss", "insert", "overwrite", "delete")


@dataclass(frozen=True)
class _WorkerRunResult:
    client_id: int
    ops_executed: int
    inline_get_checks: int
    done_ns: int
    samples_ns: Dict[str, List[int]]
    telemetry: Dict[str, object]


def _verify_worker_state(worker: KvWorker, oracle: CompiledOracle, *, phase: str) -> TupleCounts:
    live_checked = 0
    for key, expected in oracle.final_live.items():
        actual = worker.get(key)
        if actual != expected:
            raise CorrectnessError(
                f"{phase}: live key {key!r} mismatch: "
                f"expected {len(expected)} bytes, got "
                f"{'None' if actual is None else f'{len(actual)} bytes'}"
            )
        live_checked += 1

    deleted_checked = 0
    for key in oracle.final_deleted:
        actual = worker.get(key)
        if actual is not None:
            raise CorrectnessError(
                f"{phase}: deleted key {key!r} still present ({len(actual)} bytes)"
            )
        deleted_checked += 1

    return TupleCounts(live_checked=live_checked, deleted_checked=deleted_checked)


@dataclass(frozen=True)
class TupleCounts:
    live_checked: int
    deleted_checked: int


def _execute_client(
    adapter: KvAdapter,
    workload: ClientWorkload,
    oracle: CompiledOracle,
    start_gate: threading.Barrier,
) -> _WorkerRunResult:
    samples: Dict[str, List[int]] = {cat: [] for cat in LATENCY_CATEGORIES}
    worker: Optional[KvWorker] = None
    entered_timed = False
    try:
        worker = adapter.open_worker(workload.client_id)
        for op in workload.preload_ops:
            assert op.value is not None
            worker.put(op.key, op.value)

        start_gate.wait()
        entered_timed = True

        inline_checks = 0
        for op in workload.timed_ops:
            t0 = time.perf_counter_ns()
            if op.op == "get":
                actual = worker.get(op.key)
            elif op.op in ("insert", "overwrite"):
                assert op.value is not None
                worker.put(op.key, op.value)
                actual = None
            elif op.op == "delete":
                worker.delete(op.key)
                actual = None
            else:
                raise ExecutionError(f"unsupported op {op.op!r}")
            elapsed_ns = time.perf_counter_ns() - t0

            samples["overall"].append(elapsed_ns)
            samples[op.op].append(elapsed_ns)

            if op.op == "get":
                expected = oracle.expected_gets[(workload.client_id, op.seq)]
                if actual != expected:
                    raise CorrectnessError(
                        f"inline get mismatch on client={workload.client_id} seq={op.seq} "
                        f"key={op.key!r}: expected "
                        f"{'None' if expected is None else f'{len(expected)}B'}, "
                        f"got {'None' if actual is None else f'{len(actual)}B'}"
                    )
                samples["get_hit" if expected is not None else "get_miss"].append(elapsed_ns)
                inline_checks += 1

        done_ns = time.perf_counter_ns()
        telemetry = worker.telemetry()
        return _WorkerRunResult(
            client_id=workload.client_id,
            ops_executed=len(workload.timed_ops),
            inline_get_checks=inline_checks,
            done_ns=done_ns,
            samples_ns=samples,
            telemetry=telemetry,
        )
    except BaseException:
        if not entered_timed:
            try:
                start_gate.abort()
            except Exception:
                pass
        raise
    finally:
        if worker is not None:
            worker.close()


def _run_single_round(
    adapter: KvAdapter,
    plan: WorkloadPlan,
    oracle: CompiledOracle,
    *,
    round_index: int,
    verify_final: bool,
    verify_reopen: bool,
    barrier_timeout_seconds: float,
) -> tuple[Dict[str, object], Dict[str, List[int]]]:
    adapter.prepare_round(round_index)
    cleanup_performed = False
    primary_error: Optional[BaseException] = None
    try:
        started_ns_box: List[int] = []

        def _mark_start() -> None:
            started_ns_box.append(time.perf_counter_ns())

        client_count = plan.spec.clients
        start_gate = threading.Barrier(
            client_count + 1, action=_mark_start, timeout=barrier_timeout_seconds
        )

        with ThreadPoolExecutor(max_workers=client_count) as pool:
            futures = [
                pool.submit(_execute_client, adapter, cw, oracle, start_gate)
                for cw in plan.clients
            ]
            barrier_error: Optional[BaseException] = None
            try:
                start_gate.wait()
            except threading.BrokenBarrierError as exc:
                barrier_error = exc

            worker_results: List[_WorkerRunResult] = []
            first_worker_error: Optional[BaseException] = None
            for future in futures:
                try:
                    worker_results.append(future.result())
                except BaseException as exc:
                    if first_worker_error is None or (
                        isinstance(first_worker_error, threading.BrokenBarrierError)
                        and not isinstance(exc, threading.BrokenBarrierError)
                    ):
                        first_worker_error = exc

            if first_worker_error is not None:
                if isinstance(first_worker_error, HarnessError):
                    raise first_worker_error
                raise ExecutionError(
                    f"{adapter.engine}: worker failed: {type(first_worker_error).__name__}: {first_worker_error}"
                ) from first_worker_error
            if barrier_error is not None:
                raise ExecutionError(
                    f"{adapter.engine}: start barrier failed: {barrier_error}"
                ) from barrier_error

        started_ns = started_ns_box[0]
        wall_ns = max(1, max(res.done_ns for res in worker_results) - started_ns)

        round_samples: Dict[str, List[int]] = {cat: [] for cat in LATENCY_CATEGORIES}
        total_ops = 0
        total_inline_gets = 0
        per_client_telemetry: Dict[str, Dict[str, object]] = {}
        for res in worker_results:
            total_ops += res.ops_executed
            total_inline_gets += res.inline_get_checks
            for cat in LATENCY_CATEGORIES:
                round_samples[cat].extend(res.samples_ns[cat])
            if res.telemetry:
                per_client_telemetry[str(res.client_id)] = res.telemetry

        expected_total_ops = plan.spec.clients * plan.spec.ops_per_client
        if total_ops != expected_total_ops:
            raise CorrectnessError(
                f"executed op count mismatch: expected {expected_total_ops}, got {total_ops}"
            )
        if total_inline_gets != len(oracle.expected_gets):
            raise CorrectnessError(
                f"inline get check count mismatch: expected {len(oracle.expected_gets)}, "
                f"got {total_inline_gets}"
            )

        final_live_verified = 0
        final_deleted_verified = 0
        if verify_final:
            verifier = adapter.open_verifier()
            try:
                counts = _verify_worker_state(verifier, oracle, phase="final_verify")
                final_live_verified = counts.live_checked
                final_deleted_verified = counts.deleted_checked
            finally:
                verifier.close()

        reopen_verified: Optional[bool] = None
        if verify_reopen and adapter.supports_storage_reopen:
            reopened = adapter.reopen_for_verification()
            try:
                reopen_counts = _verify_worker_state(reopened, oracle, phase="reopen_verify")
                if (
                    reopen_counts.live_checked != len(oracle.final_live)
                    or reopen_counts.deleted_checked != len(oracle.final_deleted)
                ):
                    raise CorrectnessError("reopen verification did not check all expected keys")
                reopen_verified = True
            finally:
                reopened.close()

        latency_summary = {
            cat: summarize_latencies_ns(round_samples[cat]) for cat in LATENCY_CATEGORIES
        }
        round_report: Dict[str, object] = {
            "round_index": round_index,
            "throughput": compute_wall_throughput(total_ops, wall_ns),
            "latency_us": latency_summary,
            "correctness": {
                "inline_get_checks": total_inline_gets,
                "final_live_keys_verified": final_live_verified,
                "final_deleted_keys_verified": final_deleted_verified,
                "reopen_storage_verified": reopen_verified,
                "mismatches": 0,
            },
            "adapter_telemetry": per_client_telemetry,
        }
        return round_report, round_samples
    except BaseException as exc:
        primary_error = exc
        raise
    finally:
        try:
            cleanup_performed = adapter.cleanup_round(round_index)
        except Exception:
            if primary_error is None:
                raise
        if primary_error is None:
            round_report["cleanup_performed"] = cleanup_performed


def run_benchmark(
    adapter: KvAdapter,
    spec: WorkloadSpec,
    *,
    rounds: int = 1,
    verify_final: bool = True,
    verify_reopen: bool = True,
    barrier_timeout_seconds: float = 60.0,
) -> Dict[str, object]:
    """Execute a reproducible 1/N-client benchmark and return a JSON-serializable report."""
    if isinstance(rounds, bool) or not isinstance(rounds, int) or rounds < 1:
        raise ValueError("rounds must be an integer >= 1")

    adapter.validate_isolation()
    plan = generate_workload(spec)
    oracle = ReferenceModel.compile(plan)

    pooled_samples: Dict[str, List[int]] = {cat: [] for cat in LATENCY_CATEGORIES}
    round_reports: List[Dict[str, object]] = []

    for round_index in range(rounds):
        report, samples = _run_single_round(
            adapter,
            plan,
            oracle,
            round_index=round_index,
            verify_final=verify_final,
            verify_reopen=verify_reopen,
            barrier_timeout_seconds=barrier_timeout_seconds,
        )
        round_reports.append(report)
        for cat in LATENCY_CATEGORIES:
            pooled_samples[cat].extend(samples[cat])

    return {
        "schema_version": SCHEMA_VERSION,
        "timestamp_utc": utc_now_iso(),
        "status": "ok",
        "host": collect_host_metadata(),
        "harness": {
            "repo_version": read_repo_version(),
            "percentile_method": PERCENTILE_METHOD,
            "silent_retries_allowed": False,
            "silent_skipping_allowed": False,
        },
        "engine_profile": adapter.engine_profile(),
        "isolation": {
            **adapter.isolation_metadata(),
            "cleanup_enabled": adapter.cleanup,
        },
        "workload": {
            **spec.to_dict(),
            "digest_sha256": plan.digest_sha256,
            "preload_total_ops": oracle.preload_count,
            "timed_total_ops": spec.clients * spec.ops_per_client,
            "timed_op_counts": dict(plan.op_counts),
            "timed_get_hits": oracle.timed_get_hits,
            "timed_get_misses": oracle.timed_get_misses,
            "expected_final_live_keys": len(oracle.final_live),
            "expected_final_deleted_keys": len(oracle.final_deleted),
        },
        "summary": aggregate_rounds(round_reports, pooled_samples),
        "rounds": round_reports,
    }
