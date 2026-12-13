"""Accounting and an opt-in loopback TLS check for the Harbor overload drill."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import harbor_transfer_drill as transfer


class IsolationTest(unittest.TestCase):
    def test_only_explicit_forbidden_counts_as_a_scope_refusal(self):
        transfer.forbidden(MagicMock(side_effect=transfer.SDK.ServerError("forbidden")))
        for code in ("unauthorized", "busy", "unavailable", "conflict", "outcome_unknown"):
            with self.subTest(code=code), self.assertRaisesRegex(RuntimeError, "expected forbidden"):
                transfer.forbidden(MagicMock(side_effect=transfer.SDK.ServerError(code)))
        with self.assertRaisesRegex(RuntimeError, "unexpectedly succeeded"):
            transfer.forbidden(lambda: None)

    def test_batch_requires_exact_values_and_no_partial_writes(self):
        tenant = object.__new__(transfer.Tenant)
        tenant.name = "t0"
        admin = MagicMock()
        expected = [b"t0/2", b"_t0/2", b"", None, None]
        admin.kv_get_many.return_value = expected
        tenant.verify_batch(admin, 2)
        for i, wrong in enumerate([b"t0/1", b"_t1/2", None, b"", b"x"]):
            with self.subTest(index=i), self.assertRaisesRegex(RuntimeError, "atomic write"):
                admin.kv_get_many.return_value = expected[:i] + [wrong] + expected[i+1:]
                tenant.verify_batch(admin, 2)

    def test_scope_probe_rejects_extra_row_and_stale_destination_grant(self):
        tenant = object.__new__(transfer.Tenant)
        tenant.name, tenant.owner = "t0", "beta"
        reader = MagicMock()
        reader.kv_get_many.return_value = [b"t0/1", None, b"t0/1"]
        reader.document_get.return_value = {"tag": "t0/1"}
        reader.sql_read.return_value = {"rows": [["t0/1"], ["hidden"]]}
        with self.assertRaisesRegex(RuntimeError, "SQL row filter mismatch"):
            tenant.verify_scope(reader, None, 1, "beta")
        reader.sql_read.return_value = {"rows": [["t0/1"]]}
        reader.kv_get_many.side_effect = [[b"t0/1", None, b"t0/1"], [b"t0/1", b"t0"]]
        with self.assertRaisesRegex(RuntimeError, "unexpectedly succeeded"):
            tenant.verify_scope(reader, None, 1, "beta")


class BurstTest(unittest.TestCase):
    def test_no_silent_starvation_or_incomplete_accounting(self):
        tenant = MagicMock()
        tenant.name = "t0"
        attempts = [({f"burst/t0/{lane}/{i}": None for i in range(transfer.BURSTS)}, 1)
                    for lane in range(transfer.NOISY_CLIENTS)]
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            transfer.verify_burst(tenant, 0, "t0", attempts[:-1])
        attempts[0][0]["burst/t0/0/0"] = b"ok"
        with self.assertRaisesRegex(RuntimeError, "no progress"):
            transfer.verify_burst(tenant, 0, "t0", attempts)
        tenant.client.assert_not_called()

    def test_refused_write_must_be_absent(self):
        tenant = MagicMock()
        tenant.name = "t0"
        attempts = [({f"burst/t0/{lane}/{i}": b"ok" if lane == 0 else None
                      for i in range(transfer.BURSTS)}, 1) for lane in range(transfer.NOISY_CLIENTS)]
        session = tenant.client.return_value.open_session.return_value.__enter__.return_value
        session.kv_get.return_value = b"ok"
        with self.assertRaisesRegex(RuntimeError, "wrong result"):
            transfer.verify_burst(tenant, 0, "t0", attempts)

    @unittest.skipUnless(os.environ.get("EMDA_SERVER") and sys.version_info >= (3, 15),
                         "set EMDA_SERVER and use Python 3.15 for the loopback drill")
    def test_correlated_wake_and_overload(self):
        binary = Path(os.environ["EMDA_SERVER"]).resolve(strict=True)
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp, ExitStack() as stack:
            root = Path(tmp)
            ca, _ = transfer.drill.generate_self_signed_tls(root / "tls", [])
            tenants = [transfer.Tenant(root, binary, i, stack) for i in range(8)]
            # macOS has only one loopback address. Use different ports for the
            # alpha workers. The Linux drill separately exercises beta moves.
            with ExitStack() as reserved:
                for t in tenants:
                    sock = reserved.enter_context(socket.socket())
                    sock.bind(("127.0.0.1", 0))
                    t.settings["port"] = sock.getsockname()[1]
                    t.workers["alpha"] = "127.0.0.1"
            routes = [dict(id=t.name, socket=str(t.path), server_name="localhost",
                           ca_file=str(ca), max_in_flight=1) for t in tenants]
            port = transfer.launch_ingress(stack, binary, root, ca, [t.spec for t in tenants], routes)
            with ThreadPoolExecutor(8) as pool:
                list(pool.map(lambda t: t.write(t.client(port), 0), tenants))
            for t in tenants[:2]:
                t.writer(port).kv_put_many(t.batch(0))
                t.verify_batch(t.client(port), 0)
                with t.reader(port).open_session() as session:
                    t.verify_scope(session, t.client(port), 0, "alpha")
            time.sleep(1.1)
            for t in tenants:
                t.router.sleep_if_idle()
            reports = transfer.overload(tenants, port)
            for t in tenants:
                self.assertEqual([start[:2] for start in t.starts], [["alpha", 1], ["alpha", 1]])
                t.verify(t.client(port), 0)
                if t in tenants[:2]:
                    t.verify_batch(t.client(port), 0)
                self.assertEqual(len(reports[t.name]), 2)
                for report in reports[t.name]:
                    self.assertEqual(report["attempted"], report["acknowledged"] + report["busy"])
                    self.assertEqual(report["verified"], report["attempted"])
                    self.assertEqual(report["busy"] > 0, report["noisy_project"] == t.name)
                    self.assertGreaterEqual(report["acknowledged"], transfer.BURSTS)
