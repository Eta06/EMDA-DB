import socket
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from test_harbor_ebs_lifecycle import Provider

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "harbor"))
from ebs_lifecycle import EbsProject, LifecycleError
from fleet_lifecycle import request_route_status
from route import (
    load_systemd_config,
    Route, Server, SystemdProject, control_server, remove_stale_socket, settings_from,
    validate_socket_directory,
)


class RoutingTest(unittest.TestCase):
    def setUp(self):
        self.provider = Provider()
        self.provider.workers["alpha"] = "stopped"

    def route(self, port, healthy, idle_seconds=5):
        provider = self.provider
        project = EbsProject(
            {"project": "library", "volume": "volume", "workers": ["alpha", "beta"],
             "zone": "zone", "timeout_seconds": 10, "max_volume_gib": 5},
            provider.call, lambda: provider.clock, provider.pause,
        )
        settings = {"preferred_worker": "beta", "port": port, "max_connections": 2,
                    "idle_seconds": idle_seconds, "connection_seconds": 2,
                    "ready_timeout_seconds": 2}
        return Route(project, settings, healthy, lambda: provider.clock, provider.pause)

    def test_broker_wakes_existing_owner_and_relays_both_directions(self):
        with tempfile.TemporaryDirectory() as directory, socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(4)
            probe_results = iter([False, True])
            route = self.route(listener.getsockname()[1], lambda *_: next(probe_results))
            address = str(Path(directory) / "route.sock")
            with Server(address, route) as server:
                server.timeout = 4
                serving = threading.Thread(target=server.handle_request)
                serving.start()
                try:
                    with socket.socket(socket.AF_UNIX) as client:
                        client.settimeout(4)
                        client.connect(address)
                        client.sendall(b"probe")
                        client.shutdown(socket.SHUT_WR)
                        with listener.accept()[0] as worker:
                            worker.settimeout(4)
                            self.assertEqual(worker.recv(5), b"probe")
                            self.assertEqual(worker.recv(1), b"")
                            # In-flight work pins the worker despite the idle deadline.
                            self.provider.clock += 6
                            route.sleep_if_idle()
                            self.assertEqual(self.provider.events, [("start-instances", "alpha")])
                            worker.sendall(b"ready")
                        self.assertEqual(client.recv(5), b"ready")
                        self.assertEqual(client.recv(1), b"")
                finally:
                    serving.join(5)
            self.provider.clock += 6
            route.sleep_if_idle()
            self.assertEqual(self.provider.events,
                             [("start-instances", "alpha"), ("stop-instances", "alpha")])

    def test_unready_worker_never_gets_a_route_and_retries_are_bounded(self):
        route = self.route(12345, lambda *_: False)
        with self.assertRaisesRegex(LifecycleError, "readiness expired"):
            with route.connect():
                self.fail("unready worker received a connection")
        with self.assertRaisesRegex(LifecycleError, "retry delay"):
            with route.connect():
                self.fail("unexpected route during retry delay")
        self.assertIsNone(route.endpoint)
        self.assertEqual(route.active, 0)
        self.assertEqual(self.provider.events, [("start-instances", "alpha")])

    def test_always_on_leaves_the_worker_running(self):
        route = self.route(12345, lambda *_: True, idle_seconds=None)
        route.open_endpoint()
        self.provider.clock += 100
        route.sleep_if_idle()
        self.assertEqual(self.provider.events, [("start-instances", "alpha")])

    def test_private_route_status_does_not_wake_and_hides_standby_cache(self):
        route = self.route(12345, lambda *_: self.fail("Observation must not probe the worker"))
        with tempfile.TemporaryDirectory(prefix="route-", dir="/tmp") as directory:
            path = Path(directory) / "control.sock"
            with control_server(path, route):
                def status():
                    return request_route_status(path, "library", 3)

                self.assertEqual(status(), {"state": "uncached", "active": 0, "controller_term": None})
                with self.assertRaises(LifecycleError):
                    request_route_status(path, "another-project", 3)
                with route.lock:
                    self.assertEqual(status(), {"state": "busy", "active": None, "controller_term": None})
                    route.endpoint = ("127.0.0.1", 12345)
                    route.endpoint_term = 25
                with patch.object(route, "route_term", return_value=25):
                    self.assertEqual(status(), {"state": "cached", "active": 0, "controller_term": 25})
                with patch.object(route, "route_term", return_value=26):
                    self.assertEqual(status(), {"state": "uncached", "active": 0, "controller_term": 26})
                with patch.object(route, "route_term", side_effect=LifecycleError("No leadership")):
                    self.assertEqual(status(), {"state": "standby", "active": 0, "controller_term": None})
                self.assertFalse(self.provider.events)

    def test_failover_configuration_requires_distinct_private_fleet_workers(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "route.json"
            settings = {"preferred_worker": "alpha", "port": 19999, "idle_seconds": None,
                        "ready_timeout_seconds": 2, "max_connections": 4, "connection_seconds": 2,
                        "server_name": "localhost", "ca_file": "test-ca",
                        "probe_token_file": "token", "probe_credential": "operator",
                        "failover": {"workers": ["alpha", "beta"], "unreachable_seconds": 5}}
            path.touch(mode=0o600)
            path.write_text(json.dumps(settings))
            with self.assertRaisesRegex(LifecycleError, "private fleet policy"):
                settings_from(path, ["alpha", "beta"])
            self.assertEqual(settings_from(path, ["alpha", "beta"], fleet=True), settings)
            settings["failover"]["workers"] = ["alpha", "alpha"]
            path.write_text(json.dumps(settings))
            with self.assertRaisesRegex(LifecycleError, "Invalid private fleet failover policy"):
                settings_from(path, ["alpha", "beta"], fleet=True)

    def test_stale_socket_can_be_reused_without_removing_a_live_listener(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "route.sock"
            with socket.socket(socket.AF_UNIX) as listener:
                listener.bind(str(path))
                listener.listen()
                with self.assertRaisesRegex(LifecycleError, "already serving"):
                    remove_stale_socket(path)
                self.assertTrue(path.exists())
            remove_stale_socket(path)
            self.assertFalse(path.exists())
            path.write_text("preserve me")
            with self.assertRaisesRegex(LifecycleError, "not an owned socket"):
                remove_stale_socket(path)
            self.assertEqual(path.read_text(), "preserve me")

    def test_shared_socket_directory_requires_the_designated_group(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            validate_socket_directory(path, None)
            path.chmod(0o2710)
            group = path.stat().st_gid
            validate_socket_directory(path, group)
            with self.assertRaises(LifecycleError):
                validate_socket_directory(path, group + 1)
            path.chmod(0o2730)
            with self.assertRaises(LifecycleError):
                validate_socket_directory(path, group)

    def test_economy_projects_use_their_own_unit_and_others_keep_theirs(self):
        self.assertEqual(SystemdProject({"project": "free", "timeout_seconds": 2,
                                         "economy": True}).unit,
                         "emda-server-economy@free.service")
        self.assertEqual(SystemdProject({"project": "paid", "timeout_seconds": 2,
                                         "economy": False}).unit,
                         "emda-server@paid.service")
        self.assertEqual(SystemdProject({"project": "paid", "timeout_seconds": 2}).unit,
                         "emda-server@paid.service")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "project.json"
            for economy, valid in ((True, True), (False, True), ("yes", False), (1, False)):
                path.write_text(json.dumps({"project": "free", "max_volume_bytes": 1 << 20,
                                            "timeout_seconds": 10, "economy": economy}))
                path.chmod(0o600)
                if valid:
                    self.assertEqual(load_systemd_config(path)["economy"], economy)
                else:
                    with self.assertRaises(LifecycleError):
                        load_systemd_config(path)

    def test_local_worker_requires_confirmed_process_state(self):
        project = SystemdProject({"project": "library", "timeout_seconds": 2})
        states = ["ActiveState=active\nMainPID=52\n", "ActiveState=inactive\nMainPID=0\n",
                  "ActiveState=active\nMainPID=0\n"]

        def systemctl(args, **kwargs):
            self.assertEqual(args[0], "/usr/bin/systemctl")
            self.assertEqual(args[-1], "emda-server@library.service")
            self.assertGreater(kwargs["timeout"], 0)
            result = states.pop(0) if args[2] == "show" else ""
            return subprocess.CompletedProcess(args, 0, stdout=result)

        with patch("route.subprocess.run", side_effect=systemctl):
            self.assertEqual(project.operate("ensure", "local"), {"host": "127.0.0.1"})
            self.assertIsNone(project.operate("sleep"))
            with self.assertRaises(LifecycleError):
                project.operate("ensure", "local")
