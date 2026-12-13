"""Exercise every Python SDK test module against the extracted release binary."""
from pathlib import Path
import sys

from scripts.packaged_tests import run_required

SDK = Path(__file__).resolve().parents[1] / "sdk" / "python"
REQUIRED = {
    "test_atomic_kv", "test_conditional_kv", "test_emda_db", "test_harbor_grants",
    "test_kv_frames", "test_kv_get_many_tls", "test_kv_keys", "test_kv_put_frames",
    "test_kv_put_many", "test_sql_oracle",
}


def main():
    modules = REQUIRED | {path.stem for path in SDK.glob("test_*.py")}
    sys.path.insert(0, str(SDK))
    try:
        return run_required("SDK", sorted(modules))
    finally:
        sys.path.remove(str(SDK))


if __name__ == "__main__":
    raise SystemExit(main())
