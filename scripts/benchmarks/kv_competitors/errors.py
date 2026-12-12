"""Explicit exception hierarchy for the KV competitor benchmark harness.

The harness never retries failed operations silently and never silently skips
missing drivers, mismatched durability settings, or non-disposable targets.
"""

from __future__ import annotations


class HarnessError(Exception):
    """Base error for all benchmark harness failures."""


class IsolationError(HarnessError):
    """Raised when a target is not explicitly disposable or contains pre-existing state."""


class ConfigurationError(HarnessError):
    """Raised when engine transport or durability settings do not match requirements."""


class MissingDependencyError(HarnessError):
    """Raised when an optional client driver required for the chosen engine is absent."""


class CorrectnessError(HarnessError):
    """Raised when observed KV behavior diverges from the independent reference model."""


class ExecutionError(HarnessError):
    """Raised when an adapter operation fails during preload, timed run, or verification."""
