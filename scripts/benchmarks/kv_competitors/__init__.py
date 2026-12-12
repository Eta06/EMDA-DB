"""Reproducible apples-to-apples KV competitor benchmark harness."""

from __future__ import annotations

from .adapters import (
    EmdaAdapter,
    KvAdapter,
    KvWorker,
    MongoAdapter,
    PostgresAdapter,
    RedisAdapter,
    SqliteAdapter,
)
from .errors import (
    ConfigurationError,
    CorrectnessError,
    ExecutionError,
    HarnessError,
    IsolationError,
    MissingDependencyError,
)
from .runner import run_benchmark
from .stats import PERCENTILE_METHOD, SCHEMA_VERSION
from .workload import (
    CompiledOracle,
    OpWeights,
    PRESET_WEIGHTS,
    ReferenceModel,
    WorkloadPlan,
    WorkloadSpec,
    generate_workload,
)

__all__ = [
    "CompiledOracle",
    "ConfigurationError",
    "CorrectnessError",
    "EmdaAdapter",
    "ExecutionError",
    "HarnessError",
    "IsolationError",
    "KvAdapter",
    "KvWorker",
    "MissingDependencyError",
    "MongoAdapter",
    "OpWeights",
    "PERCENTILE_METHOD",
    "PRESET_WEIGHTS",
    "PostgresAdapter",
    "RedisAdapter",
    "ReferenceModel",
    "SCHEMA_VERSION",
    "SqliteAdapter",
    "WorkloadPlan",
    "WorkloadSpec",
    "generate_workload",
    "run_benchmark",
]
