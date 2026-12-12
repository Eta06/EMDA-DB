"""Allow running via `python3 -m scripts.benchmarks.kv_competitors`."""

from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
