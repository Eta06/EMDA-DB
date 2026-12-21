import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parent))
import harbor_storage_drill as drill

HARBOR = Path(__file__).resolve().parents[2] / "deploy" / "harbor"
sys.path.insert(0, str(HARBOR))
import term_provider
from ebs_lifecycle import LifecycleError


class BackendStateTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.runtime = Path(temporary.name)
        drill.initial_placement(self.runtime)

    def call(self, action, worker, epoch, previous=None):
        return drill.operate_backend(self.runtime, {
            "action": action, "project": drill.PROJECT, "worker": worker,
            "epoch": epoch, "previous": previous,
        })

    def test_claim_retire_move_and_sleep_use_real_durable_state(self):
        with patch.object(drill, "start_gateway") as start, patch.object(drill, "stop_gateway") as stop:
            self.assertEqual(self.call("claim", "alpha", 1),
                             {"epoch": 1, "owner": "alpha", "active": False})
            self.assertEqual(self.call("ensure", "alpha", 1)["active"], True)
            start.assert_called_once_with(self.runtime, "alpha")
            self.assertEqual(json.loads((self.runtime / "placement.json").read_text())["active"], True)

            retirement = {"action": "retire", "project": drill.PROJECT, "worker": "alpha",
                          "epoch": 1, "previous": None}
            self.assertEqual(drill.retire(self.runtime, retirement)["active"], False)
            stop.assert_called_once_with(self.runtime, "alpha")
            self.assertEqual(self.call("claim", "beta", 2, "alpha"),
                             {"epoch": 2, "owner": "beta", "active": False})
            self.assertEqual(self.call("ensure", "beta", 2)["active"], True)
            self.assertEqual(start.call_args_list[-1].args, (self.runtime, "beta"))
            self.assertEqual(self.call("sleep", "beta", 2)["active"], False)
            self.assertEqual(stop.call_args_list[-1].args, (self.runtime, "beta"))

    def test_stale_claim_and_mismatched_retirement_do_not_touch_gateway(self):
        with patch.object(drill, "start_gateway"), patch.object(drill, "stop_gateway") as stop:
            self.call("claim", "alpha", 1)
            self.call("ensure", "alpha", 1)
            with self.assertRaisesRegex(drill.DrillError, "does not follow"):
                self.call("claim", "beta", 2, "beta")
            retirement = {"action": "retire", "project": drill.PROJECT, "worker": "alpha",
                          "epoch": 2, "previous": None}
            with self.assertRaisesRegex(drill.DrillError, "does not match"):
                drill.retire(self.runtime, retirement)
            stop.assert_not_called()
            self.assertEqual(drill.placement(self.runtime)["owner"], "alpha")
            self.assertTrue(drill.placement(self.runtime)["active"])

    def test_idempotent_claim_leaves_owner_inactive(self):
        with patch.object(drill, "start_gateway"), patch.object(drill, "stop_gateway") as stop:
            self.call("claim", "alpha", 1)
            self.call("ensure", "alpha", 1)
            self.assertEqual(self.call("claim", "alpha", 1),
                             {"epoch": 1, "owner": "alpha", "active": False})
            stop.assert_called_once_with(self.runtime, "alpha")

    def test_actual_term_provider_gates_replacement_claim_on_retirement(self):
        provider = self.runtime / "provider"
        provider.mkdir(mode=0o700)
        events = []

        def backend(request, _remaining, _guard):
            events.append((request["action"], request["worker"], request["epoch"]))
            return drill.operate_backend(self.runtime, request)

        def fence(request, _remaining, _guard):
            events.append(("retire", request["worker"], request["epoch"]))
            return drill.retire(self.runtime, request)

        def call(action, worker, epoch, term, previous=None):
            return term_provider.operate(
                provider, drill.request(action, worker, epoch, term, previous), backend, 2, fence)

        with patch.object(drill, "start_gateway"), patch.object(drill, "stop_gateway"):
            self.assertEqual(call("claim", "alpha", 1, 100)["controller_term"], 100)
            self.assertTrue(call("ensure", "alpha", 1, 100)["active"])
            events.clear()
            self.assertEqual(call("claim", "beta", 2, 101, "alpha")["epoch"], 2)
            self.assertEqual(events, [("inspect", "beta", 2), ("inspect", "alpha", 1),
                                      ("retire", "alpha", 1), ("claim", "beta", 2)])
            self.assertTrue(call("ensure", "beta", 2, 101)["active"])
            count = len(events)
            with self.assertRaisesRegex(LifecycleError, "old controller term"):
                call("sleep", "beta", 2, 100)
            self.assertEqual(len(events), count)


class ProcessAndIoSafetyTest(unittest.TestCase):
    def test_process_identity_checks_command_and_start_time(self):
        with tempfile.TemporaryDirectory() as temporary:
            proc = Path(temporary) / "42"
            proc.mkdir()
            command = ["/usr/bin/qemu-nbd", "--socket=/private/volume.sock"]
            (proc / "cmdline").write_bytes(b"\0".join(map(os.fsencode, command)) + b"\0")
            fields = ["S"] + ["0"] * 18 + ["777"]
            (proc / "stat").write_text("42 (qemu-nbd) " + " ".join(fields))
            record = {"pid": 42, "start_time": 777, "command": command}
            self.assertTrue(drill.process_matches(record, Path(temporary)))
            self.assertFalse(drill.process_matches(record | {"start_time": 778}, Path(temporary)))
            self.assertFalse(drill.process_matches(record | {"command": ["other"]}, Path(temporary)))
            self.assertFalse(drill.process_matches(record | {"pid": 43}, Path(temporary)))

    def test_only_whole_nbd_device_names_are_accepted(self):
        self.assertEqual(drill.device_name("/dev/nbd12"), "nbd12")
        for path in ("/dev/sda", "/dev/nbd0p1", "/dev/nbd0/../nbd1", "nbd0"):
            with self.subTest(path=path), self.assertRaises(drill.DrillError):
                drill.device_name(path)

    def test_one_post_fence_ack_fails_immediately(self):
        with patch.object(drill, "write_sync", side_effect=[
            None, OSError(errno.EIO, "late disconnect")
        ]) as write:
            with self.assertRaisesRegex(drill.DrillError, "acknowledged"):
                drill.expect_revoked_write(1, bytes(drill.BLOCK), 0)
            write.assert_called_once()

    def test_revoked_write_requires_a_storage_error(self):
        with patch.object(drill.os, "pwrite", side_effect=OSError(errno.ENOTCONN, "closed")):
            self.assertEqual(drill.expect_revoked_write(1, bytes(drill.BLOCK), 0), "ENOTCONN")
        with patch.object(drill.os, "pwrite", side_effect=OSError(errno.EBADF, "bad fd")):
            with self.assertRaisesRegex(drill.DrillError, "Unexpected post-fence"):
                drill.expect_revoked_write(1, bytes(drill.BLOCK), 0)

    def test_endpoint_probe_uses_the_independent_worker_uid(self):
        completed = subprocess.CompletedProcess([], 0, stdout=json.dumps({"errno": errno.EACCES}))
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(drill.shutil, "which", return_value="/usr/bin/setpriv"), \
                patch.object(drill.subprocess, "run", return_value=completed) as run:
            self.assertEqual(drill.endpoint_probe("alpha", Path(temporary), "beta"), errno.EACCES)
            command = run.call_args.args[0]
            self.assertIn(f"--reuid={drill.WORKER_UIDS['alpha']}", command)
            self.assertIn("--clear-groups", command)
            self.assertTrue(command[-1].endswith("beta/volume.sock"))

    def test_markers_are_unique_full_blocks(self):
        old = drill.marker("OLD", "fixed-run")
        new = drill.marker("NEW", "fixed-run")
        self.assertEqual(len(old), drill.BLOCK)
        self.assertEqual(len(new), drill.BLOCK)
        self.assertNotEqual(old, new)


if __name__ == "__main__":
    unittest.main()
