"""Latency percentile statistics, wall throughput, and version/host metadata."""

from __future__ import annotations

from datetime import datetime, timezone
import math
import os
from pathlib import Path
import platform
import re
import statistics
import sys
from typing import Dict, Iterable, List, Optional, Sequence

SCHEMA_VERSION = "kv_competitors.v1"
PERCENTILE_METHOD = "nearest_rank"


def nearest_rank_percentile(sorted_values: Sequence[int], fraction: float) -> int:
    """Return the exact nearest-rank percentile value from a non-empty sorted list."""
    if not sorted_values:
        raise ValueError("cannot compute percentile of empty sample list")
    if not 0.0 < fraction <= 1.0:
        raise ValueError("fraction must be in (0, 1]")
    index = max(0, min(len(sorted_values) - 1, math.ceil(fraction * len(sorted_values)) - 1))
    return sorted_values[index]


def summarize_latencies_ns(samples_ns: Sequence[int]) -> Optional[Dict[str, object]]:
    """Compute latency stats in microseconds from integer nanosecond samples."""
    if not samples_ns:
        return None
    for sample in samples_ns:
        if isinstance(sample, bool) or not isinstance(sample, int) or sample < 0:
            raise ValueError(f"invalid nanosecond sample: {sample!r}")
    ordered = sorted(samples_ns)
    count = len(ordered)
    return {
        "count": count,
        "min_us": round(ordered[0] / 1000.0, 3),
        "mean_us": round((sum(ordered) / count) / 1000.0, 3),
        "p50_us": round(nearest_rank_percentile(ordered, 0.50) / 1000.0, 3),
        "p95_us": round(nearest_rank_percentile(ordered, 0.95) / 1000.0, 3),
        "p99_us": round(nearest_rank_percentile(ordered, 0.99) / 1000.0, 3),
        "max_us": round(ordered[-1] / 1000.0, 3),
    }


def compute_wall_throughput(total_ops: int, wall_ns: int) -> Dict[str, object]:
    if total_ops < 0:
        raise ValueError("total_ops must be non-negative")
    if isinstance(wall_ns, bool) or not isinstance(wall_ns, int) or wall_ns <= 0:
        raise ValueError("wall_ns must be a positive integer")
    wall_seconds = wall_ns / 1e9
    return {
        "total_ops": total_ops,
        "wall_ns": wall_ns,
        "wall_ms": round(wall_ns / 1e6, 3),
        "wall_ops_per_sec": round(total_ops / wall_seconds, 3),
    }


def aggregate_rounds(rounds: Sequence[Dict[str, object]], pooled_samples_by_category: Dict[str, List[int]]) -> Dict[str, object]:
    """Summarize repeated rounds via medians across rounds and pooled latency percentiles."""
    if not rounds:
        raise ValueError("cannot aggregate zero rounds")

    wall_ops = [float(r["throughput"]["wall_ops_per_sec"]) for r in rounds]
    wall_ms = [float(r["throughput"]["wall_ms"]) for r in rounds]
    overall_p50 = [float(r["latency_us"]["overall"]["p50_us"]) for r in rounds]
    overall_p95 = [float(r["latency_us"]["overall"]["p95_us"]) for r in rounds]
    overall_p99 = [float(r["latency_us"]["overall"]["p99_us"]) for r in rounds]
    overall_max = [float(r["latency_us"]["overall"]["max_us"]) for r in rounds]

    pooled_latency: Dict[str, Optional[Dict[str, object]]] = {}
    for category, samples in pooled_samples_by_category.items():
        pooled_latency[category] = summarize_latencies_ns(samples)

    return {
        "rounds": len(rounds),
        "percentile_method": PERCENTILE_METHOD,
        "median_wall_ops_per_sec": round(statistics.median(wall_ops), 3),
        "min_wall_ops_per_sec": round(min(wall_ops), 3),
        "max_wall_ops_per_sec": round(max(wall_ops), 3),
        "median_wall_ms": round(statistics.median(wall_ms), 3),
        "median_round_overall_us": {
            "p50_us": round(statistics.median(overall_p50), 3),
            "p95_us": round(statistics.median(overall_p95), 3),
            "p99_us": round(statistics.median(overall_p99), 3),
            "max_us": round(statistics.median(overall_max), 3),
        },
        "pooled_latency_us": pooled_latency,
    }


def read_repo_version(repo_root: Optional[Path] = None) -> Optional[str]:
    """Parse package version from Cargo.toml without invoking git or subprocesses."""
    root = repo_root or Path(__file__).resolve().parents[3]
    cargo = root / "Cargo.toml"
    if not cargo.is_file():
        return None
    text = cargo.read_text(encoding="utf-8")
    in_package = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_package = stripped == "[package]"
            continue
        if in_package:
            match = re.match(r'^version\s*=\s*"([^"]+)"', stripped)
            if match:
                return match.group(1)
    return None


def read_emda_sdk_version(repo_root: Optional[Path] = None) -> Optional[str]:
    """Parse EMDA Python SDK version from sdk/python/pyproject.toml if present."""
    root = repo_root or Path(__file__).resolve().parents[3]
    pyproject = root / "sdk" / "python" / "pyproject.toml"
    if not pyproject.is_file():
        return None
    text = pyproject.read_text(encoding="utf-8")
    in_project = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_project = stripped == "[project]"
            continue
        if in_project:
            match = re.match(r'^version\s*=\s*"([^"]+)"', stripped)
            if match:
                return match.group(1)
    return None


def collect_host_metadata() -> Dict[str, object]:
    return {
        "os": platform.system(),
        "os_release": platform.release(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "python_executable_name": Path(sys.executable).name if sys.executable else None,
    }


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
