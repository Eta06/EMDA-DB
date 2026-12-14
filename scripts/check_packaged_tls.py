"""Require certificate and Harbor admission tests on the packaged server."""
from scripts.packaged_tests import run_required

MODULES = (
    "scripts.tests.test_harbor_transfer_drill.SingleSlotTest",
    "scripts.tests.test_crl_rollout",
    "scripts.tests.test_publish_crl",
    "scripts.tests.test_tls_chain_rotation",
    "scripts.tests.test_tls_management_rotation",
)


def main():
    return run_required("TLS", MODULES)


if __name__ == "__main__":
    raise SystemExit(main())
