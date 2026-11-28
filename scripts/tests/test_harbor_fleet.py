from contextlib import redirect_stderr
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[2] / "deploy" / "harbor"
sys.path.insert(0, str(DEPLOY))
from fleet_lifecycle import FleetProject, LifecycleError, request_routed_move
from route import Route, control_server


class FleetTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = {"project": "library", "workers": {"alpha": "10.0.0.2", "beta": "10.0.0.3"},
                       "timeout_seconds": 1}
        self.owner = None
        self.epoch = 0
        self.active = False
        self.fence = True
        self.drop_reply = False
        self.calls = []

    def call(self, request, timeout):
        self.assertGreater(timeout, 0)
        action, worker, epoch = (request[key] for key in ("action", "worker", "epoch"))
        self.calls.append((action, worker, epoch))
        if action == "claim" and (worker, epoch) != (self.owner, self.epoch):
            self.assertEqual(request["previous"], self.owner)
            self.assertEqual(epoch, self.epoch + 1)
            if not self.fence:
                raise LifecycleError("old writer still owns storage")
            self.active = False
            self.owner, self.epoch = worker, epoch
            if self.drop_reply:
                raise LifecycleError("reply lost after transfer")
        self.assertEqual((worker, epoch), (self.owner, self.epoch))
        self.active = action == "ensure"
        return {"epoch": epoch, "owner": worker, "active": self.active}

    def controller(self, provider=None):
        return FleetProject(self.config, self.root, provider or self.call)

    def test_unconfirmed_fence_and_lost_reply_never_start_a_second_owner(self):
        project = self.controller()
        self.assertEqual(project.operate("ensure", "alpha"), {"host": "10.0.0.2", "epoch": 1})
        self.fence = False
        with self.assertRaises(LifecycleError):
            project.operate("move", "beta")
        self.assertEqual(self.owner, "alpha")
        self.assertTrue(self.active)
        self.assertNotIn(("ensure", "beta", 2), self.calls)
        self.assertEqual(self.controller().operate("status"),
                         {"epoch": 2, "owner": "alpha", "target": "beta"})
        self.fence = True
        self.drop_reply = True
        with self.assertRaises(LifecycleError):
            self.controller().operate("move", "beta")
        self.assertFalse(self.active)
        self.assertNotIn(("ensure", "beta", 2), self.calls)
        self.assertEqual(self.controller().operate("ensure", "alpha"),
                         {"host": "10.0.0.3", "epoch": 2})
        self.controller().operate("sleep")
        self.assertFalse(self.active)

    def test_router_fails_over_only_after_unreachable_owner_and_confirmed_fence(self):
        settings = {"preferred_worker": "alpha", "port": 19999, "idle_seconds": None,
                    "connection_seconds": 2, "ready_timeout_seconds": 2,
                    "failover": {"workers": ["alpha", "beta"], "unreachable_seconds": 5}}
        clock = 0
        old_reachable = False

        def sleep(seconds):
            nonlocal clock
            clock += seconds

        route = Route(self.controller(), settings, lambda endpoint, _: endpoint[0] == "10.0.0.3",
                      lambda: clock, sleep)

        def tcp_connection(endpoint, **_):
            self.assertEqual(endpoint, ("10.0.0.2", 19999))
            if old_reachable:
                return MagicMock()
            raise ConnectionRefusedError

        with patch("route.socket.create_connection", side_effect=tcp_connection):
            with self.assertRaisesRegex(LifecycleError, "readiness expired"):
                route.open_endpoint()
            self.assertEqual(self.owner, "alpha")
            sleep(6)
            old_reachable = True
            with self.assertRaisesRegex(LifecycleError, "readiness expired"):
                route.open_endpoint()
            self.assertNotIn(("claim", "beta", 2), self.calls)

            old_reachable = False
            sleep(6)
            with self.assertRaisesRegex(LifecycleError, "readiness expired"):
                route.open_endpoint()
            sleep(6)
            route.active = 1
            with self.assertRaisesRegex(LifecycleError, "readiness expired"):
                route.open_endpoint()
            route.active = 0
            self.assertNotIn(("claim", "beta", 2), self.calls)

            sleep(6)
            self.fence = False
            with self.assertRaisesRegex(LifecycleError, "old writer still owns storage"):
                route.open_endpoint()
            self.assertIsNone(route.endpoint)
            self.assertNotIn(("ensure", "beta", 2), self.calls)
            self.assertEqual(self.controller().operate("status"),
                             {"owner": "alpha", "target": "beta", "epoch": 2})

            self.fence = True
            restarted = Route(self.controller(), settings, route.healthy, lambda: clock, sleep)
            self.assertEqual(restarted.open_endpoint(), ("10.0.0.3", 19999))
            self.assertEqual(self.controller().operate("status"),
                             {"owner": "beta", "target": None, "epoch": 2})
            self.assertEqual(self.calls[-2:], [("claim", "beta", 2), ("ensure", "beta", 2)])

    def test_planned_transfer_drains_connections_and_drives_the_existing_router(self):
        settings = {"preferred_worker": "alpha", "port": 19999, "idle_seconds": None,
                    "connection_seconds": 5, "ready_timeout_seconds": 2}
        route = Route(self.controller(), settings, lambda *_: True)
        control = self.root / "move.sock"
        results = []
        errors = []

        def move():
            try:
                results.append(request_routed_move(control, "library", "beta", 4))
            except Exception as error:
                errors.append(error)

        with control_server(control, route), patch("route.socket.create_connection", return_value=MagicMock()):
            with self.assertRaises(LifecycleError):
                request_routed_move(control, "neighbor", "beta", 4)
            self.assertIsNone(self.owner)
            with route.connect():
                self.assertEqual(route.endpoint[0], "10.0.0.2")
                mover = threading.Thread(target=move)
                mover.start()
                deadline = time.monotonic() + 2
                while not route.moving and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(route.moving)
                self.assertEqual(self.calls, [("claim", "alpha", 1), ("ensure", "alpha", 1)])
            mover.join(5)
            self.assertFalse(mover.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(results, [{"owner": "beta", "epoch": 2}])
            self.assertEqual(self.calls[-3:], [("sleep", "alpha", 1), ("claim", "beta", 2),
                                              ("ensure", "beta", 2)])
            with route.connect():
                self.assertEqual(route.endpoint[0], "10.0.0.3")

    def test_planned_transfer_with_lost_claim_reply_keeps_the_epoch_pending(self):
        settings = {"preferred_worker": "alpha", "port": 19999, "idle_seconds": None,
                    "connection_seconds": 5, "ready_timeout_seconds": 2}
        route = Route(self.controller(), settings, lambda *_: True)
        self.assertEqual(route.open_endpoint()[0], "10.0.0.2")
        self.drop_reply = True
        with self.assertRaisesRegex(LifecycleError, "reply lost"):
            route.move("beta")
        self.assertIsNone(route.endpoint)
        self.assertFalse(route.moving)
        self.assertEqual(self.controller().operate("status"),
                         {"owner": "alpha", "target": "beta", "epoch": 2})
        self.assertEqual(route.move("beta"), {"owner": "beta", "epoch": 2})
        self.assertEqual(self.calls.count(("sleep", "alpha", 1)), 1)

    def test_stale_provider_response_leaves_the_durable_intent_pending(self):
        project = self.controller(lambda *_: {"epoch": 0, "owner": "beta", "active": False})
        with self.assertRaises(LifecycleError):
            project.operate("ensure", "beta")
        self.assertEqual(project.operate("status"), {"epoch": 1, "owner": None, "target": "beta"})

    def test_controller_process_death_after_provider_claim_resumes_the_same_epoch(self):
        if os.name != "posix":
            self.skipTest("requires POSIX process groups")
        marker = self.root / "claimed"
        ready = self.root / "claim-synchronized"
        provider = self.root / "provider"
        provider.write_text(
            f"#!{sys.executable}\n"
            "import json, os, pathlib, sys, time\n"
            f"marker = pathlib.Path({str(marker)!r})\n"
            f"ready = pathlib.Path({str(ready)!r})\n"
            "request = json.load(sys.stdin)\n"
            "if request['action'] == 'claim' and not marker.exists():\n"
            "    with marker.open('x') as file:\n"
            "        file.write(str(request['epoch']))\n"
            "        file.flush()\n"
            "        os.fsync(file.fileno())\n"
            "    directory = os.open(marker.parent, os.O_RDONLY | os.O_DIRECTORY)\n"
            "    os.fsync(directory)\n"
            "    os.close(directory)\n"
            "    ready.touch()\n"
            "    time.sleep(30)\n"
            "assert int(marker.read_text()) == request['epoch']\n"
            "print(json.dumps({'owner':request['worker'], 'epoch':request['epoch'],\n"
            "                  'active':request['action'] == 'ensure'}))\n"
        )
        provider.chmod(0o700)
        config = self.root / "project.json"
        config.write_text(json.dumps(self.config | {
            "provider": str(provider), "max_volume_bytes": 1 << 20, "timeout_seconds": 10,
        }))
        command = [sys.executable, str(DEPLOY / "fleet_lifecycle.py"),
                   str(config), str(self.root)]
        with subprocess.Popen([*command, "move", "beta"], start_new_session=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as controller:
            try:
                deadline = time.monotonic() + 5
                while not ready.exists():
                    self.assertIsNone(controller.poll(), "controller exited before storage claim")
                    self.assertLess(time.monotonic(), deadline, "storage claim did not start")
                    time.sleep(0.02)
            finally:
                if controller.poll() is None:
                    os.killpg(controller.pid, signal.SIGKILL)
                controller.wait(timeout=5)
        status = subprocess.check_output([*command, "status"], timeout=5)
        self.assertEqual(json.loads(status), {"owner": None, "target": "beta", "epoch": 1})
        metrics = subprocess.check_output([*command, "status", "--prometheus"], text=True, timeout=5)
        self.assertIn('emda_harbor_placement_epoch{project="library"} 1\n', metrics)
        self.assertIn('emda_harbor_placement_transfer_pending{project="library"} 1\n', metrics)
        collection = self.root / "placement.prom"
        written = subprocess.check_output([*command, "status", "--prometheus-file", str(collection)],
                                          text=True, timeout=5)
        self.assertEqual(written, "")
        self.assertIn('emda_harbor_collection_timestamp_seconds{project="library",signal="placement"} ',
                      collection.read_text())
        self.assertEqual(collection.stat().st_mode & 0o077, 0)
        recovered = subprocess.check_output([*command, "move", "beta"], timeout=5)
        self.assertEqual(json.loads(recovered), {"host": "10.0.0.3", "epoch": 1})

    def parse_audit_lines(self, stderr_text):
        events = []
        for line in stderr_text.splitlines():
            if line.startswith("{"):
                event = json.loads(line)
                self.assertEqual(set(event), {"project", "epoch", "worker", "action", "result"})
                events.append(event)
        return events

    def test_unavailable_audit_sink_does_not_interrupt_transfer(self):
        sink = MagicMock()
        sink.write.side_effect = OSError("audit sink unavailable")
        project = self.controller()
        with patch("fleet_lifecycle.sys.stderr", sink):
            self.assertEqual(project.operate("ensure", "alpha")["epoch"], 1)
            self.assertEqual(project.operate("move", "beta")["epoch"], 2)
        self.assertEqual(project.operate("status"), {"epoch": 2, "owner": "beta", "target": None})

    def test_audit_events_cover_fence_denial_same_epoch_retry_and_ready_routes(self):
        settings = {"preferred_worker": "alpha", "port": 19999, "idle_seconds": None,
                    "connection_seconds": 5, "ready_timeout_seconds": 2,
                    "failover": {"workers": ["alpha", "beta"], "unreachable_seconds": 5}}
        clock = 0

        def sleep(seconds):
            nonlocal clock
            clock += seconds

        stderr = io.StringIO()
        route = Route(self.controller(), settings, lambda endpoint, _: endpoint[0] == "10.0.0.3",
                      lambda: clock, sleep)
        with redirect_stderr(stderr), patch("route.socket.create_connection", side_effect=ConnectionRefusedError):
            with self.assertRaisesRegex(LifecycleError, "readiness expired"):
                route.open_endpoint()
            self.assertEqual(self.parse_audit_lines(stderr.getvalue()), [
                {"project": "library", "epoch": 1, "worker": "alpha", "action": "transfer_intent", "result": "recorded"},
                {"project": "library", "epoch": 1, "worker": "alpha", "action": "claim", "result": "confirmed"},
            ])
            stderr.seek(0)
            stderr.truncate(0)
            sleep(6)
            self.fence = False
            with self.assertRaisesRegex(LifecycleError, "old writer still owns storage"):
                route.open_endpoint()
            self.assertEqual(self.parse_audit_lines(stderr.getvalue()), [
                {"project": "library", "epoch": 2, "worker": "beta", "action": "transfer_intent", "result": "recorded"},
                {"project": "library", "epoch": 2, "worker": "beta", "action": "claim", "result": "uncertain"},
            ])
            self.assertNotIn("old writer still owns storage", stderr.getvalue())

            stderr.seek(0)
            stderr.truncate(0)
            self.fence = True
            restarted = Route(self.controller(), settings, route.healthy, lambda: clock, sleep)
            self.assertEqual(restarted.open_endpoint(), ("10.0.0.3", 19999))
            self.assertEqual(restarted.open_endpoint(), ("10.0.0.3", 19999))
            self.assertEqual(self.parse_audit_lines(stderr.getvalue()), [
                {"project": "library", "epoch": 2, "worker": "beta", "action": "claim", "result": "confirmed"},
                {"project": "library", "epoch": 2, "worker": "beta", "action": "route", "result": "ready"},
            ])

        stderr.seek(0)
        stderr.truncate(0)
        ready_route = Route(self.controller(), settings, lambda *_: True)
        with redirect_stderr(stderr):
            self.assertEqual(ready_route.open_endpoint(), ("10.0.0.3", 19999))
            self.drop_reply = True
            with self.assertRaisesRegex(LifecycleError, "reply lost"):
                ready_route.move("alpha")
            self.drop_reply = False
            self.assertEqual(ready_route.move("alpha"), {"owner": "alpha", "epoch": 3})
        self.assertEqual(self.parse_audit_lines(stderr.getvalue()), [
            {"project": "library", "epoch": 2, "worker": "beta", "action": "route", "result": "ready"},
            {"project": "library", "epoch": 3, "worker": "alpha", "action": "transfer_intent", "result": "recorded"},
            {"project": "library", "epoch": 3, "worker": "alpha", "action": "claim", "result": "uncertain"},
            {"project": "library", "epoch": 3, "worker": "alpha", "action": "claim", "result": "confirmed"},
            {"project": "library", "epoch": 3, "worker": "alpha", "action": "route", "result": "ready"},
        ])
        self.assertNotIn("reply lost", stderr.getvalue())

    def test_cli_preserves_stdout_exit_and_hides_provider_output_on_fence_denial_and_retry(self):
        deny = self.root / "deny"
        provider = self.root / "provider"
        provider.write_text(
            f"#!{sys.executable}\n"
            "import json, pathlib, sys\n"
            f"deny = pathlib.Path({str(deny)!r})\n"
            "request = json.load(sys.stdin)\n"
            "if request['action'] == 'claim' and request['epoch'] == 2 and deny.exists():\n"
            "    print('PROVIDER_STDOUT_SECRET_123')\n"
            "    print('PROVIDER_STDERR_SECRET_456', file=sys.stderr)\n"
            "    sys.exit(1)\n"
            "print(json.dumps({'owner': request['worker'], 'epoch': request['epoch'],\n"
            "                  'active': request['action'] == 'ensure'}))\n"
        )
        provider.chmod(0o700)
        config = self.root / "project.json"
        config.write_text(json.dumps(self.config | {
            "provider": str(provider), "max_volume_bytes": 1 << 20, "timeout_seconds": 10,
        }))
        command = [sys.executable, str(DEPLOY / "fleet_lifecycle.py"), str(config), str(self.root)]

        initial = subprocess.run([*command, "move", "alpha"], capture_output=True, text=True, timeout=5)
        self.assertEqual(initial.returncode, 0)
        self.assertEqual(json.loads(initial.stdout), {"epoch": 1, "host": "10.0.0.2"})

        deny.touch()
        denied = subprocess.run([*command, "move", "beta"], capture_output=True, text=True, timeout=5)
        self.assertEqual(denied.returncode, 1)
        self.assertEqual(denied.stdout, "")
        self.assertIn("Fleet transition unavailable. Inspect the durable state before retrying.",
                      denied.stderr)
        self.assertNotIn("PROVIDER_STDOUT_SECRET_123", denied.stdout + denied.stderr)
        self.assertNotIn("PROVIDER_STDERR_SECRET_456", denied.stdout + denied.stderr)
        self.assertEqual(self.parse_audit_lines(denied.stderr), [
            {"project": "library", "epoch": 2, "worker": "beta", "action": "transfer_intent", "result": "recorded"},
            {"project": "library", "epoch": 2, "worker": "beta", "action": "claim", "result": "uncertain"},
        ])

        deny.unlink()
        retried = subprocess.run([*command, "move", "beta"], capture_output=True, text=True, timeout=5)
        self.assertEqual(retried.returncode, 0)
        self.assertEqual(json.loads(retried.stdout), {"epoch": 2, "host": "10.0.0.3"})
        self.assertNotIn("PROVIDER_STDOUT_SECRET_123", retried.stdout + retried.stderr)
        self.assertNotIn("PROVIDER_STDERR_SECRET_456", retried.stdout + retried.stderr)
        self.assertEqual(self.parse_audit_lines(retried.stderr), [
            {"project": "library", "epoch": 2, "worker": "beta", "action": "claim", "result": "confirmed"},
        ])
