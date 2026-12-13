import socket
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_harbor_ebs_lifecycle import Provider

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "harbor"))
from ebs_lifecycle import EbsProject, LifecycleError
from fleet_lifecycle import request_route_status
from route import (
    load_systemd_config, readiness_probe, relay,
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

    def test_worker_tcp_does_not_wait_for_ack_between_small_tls_records(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            route = self.route(listener.getsockname()[1], lambda *_: True)
            with route.connect() as upstream:
                self.assertTrue(upstream.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY))
            self.assertEqual(route.active, 0)

    def test_failed_tcp_setup_releases_connection_without_invalidating_owner(self):
        route = self.route(12345, lambda *_: True)
        with patch("route.socket.create_connection") as connect:
            upstream = connect.return_value
            upstream.setsockopt.side_effect = OSError("socket option failed")
            with self.assertRaisesRegex(OSError, "socket option failed"):
                with route.connect():
                    self.fail("failed setup exposed an upstream socket")
            upstream.__exit__.assert_called_once()
        self.assertEqual(route.active, 0)
        self.assertIsNotNone(route.endpoint)

    def test_successful_but_late_probe_is_not_cached(self):
        def delayed(endpoint, timeout):
            self.provider.pause(timeout)
            return True

        route = self.route(12345, delayed)
        with self.assertRaisesRegex(LifecycleError, "readiness expired"):
            route.open_endpoint()
        self.assertIsNone(route.endpoint)
        self.assertEqual(route.active, 0)
        with self.assertRaisesRegex(LifecycleError, "retry delay"):
            route.open_endpoint()

    def test_transfer_ending_at_wait_deadline_cannot_admit_a_connection(self):
        route = self.route(12345, lambda *_: True)
        route.moving = True

        def finish(delay):
            self.provider.pause(delay)
            route.moving = False

        with patch.object(route.drained, "wait", side_effect=finish), \
                patch("route.socket.create_connection") as connect:
            with self.assertRaisesRegex(LifecycleError, "Timed out"):
                with route.connect():
                    self.fail("late request was admitted")
            connect.assert_not_called()
        self.assertEqual(route.active, 0)
        self.assertEqual(self.provider.events, [])

    def test_late_drain_does_not_move_the_worker(self):
        route = self.route(12345, lambda *_: True)
        route.project = Mock(workers={"beta": "127.0.0.2"})
        route.project.operate.return_value = {"owner": "alpha", "target": None,
                                              "host": "127.0.0.2", "epoch": 2}
        route.active = 1
        route.endpoint = ("127.0.0.1", 12345)

        def finish(delay):
            self.provider.pause(delay)
            route.active = 0

        with patch.object(route.drained, "wait", side_effect=finish):
            with self.assertRaisesRegex(LifecycleError, "Timed out"):
                route.move("beta")
        route.project.operate.assert_not_called()
        self.assertFalse(route.moving)
        self.assertEqual(route.endpoint, ("127.0.0.1", 12345))

    def test_relay_does_not_forward_bytes_after_deadline(self):
        for leased in (False, True):
            for stage in ("select", "recv"):
                with self.subTest(leased=leased, stage=stage):
                    source, target = Mock(), Mock()
                    clock = SimpleNamespace(monotonic=lambda: self.provider.clock)

                    def select(_timeout):
                        if stage == "select":
                            self.provider.pause(2)
                        return [(SimpleNamespace(fileobj=source), 1)]

                    def read(_size):
                        self.provider.pause(2)
                        return b"late"

                    source.recv.side_effect = read
                    lease = (lambda: float("inf")) if leased else None
                    with patch("route.time", clock), patch("route.selectors.DefaultSelector") as factory:
                        factory.return_value.__enter__.return_value.select.side_effect = select
                        relay(source, target, 2, lease)
                    if stage == "select":
                        source.recv.assert_not_called()
                    target.sendall.assert_not_called()
                    target.send.assert_not_called()

    def test_relay_preserves_a_submillisecond_remaining_budget(self):
        # A real selector and sockets, with an injected clock advancing
        # between recv and send. No dependency on scheduler precision.
        client, source = socket.socketpair()
        target, worker = socket.socketpair()
        with client, source, target, worker:
            client.sendall(b"data")
            worker.settimeout(2)
            clock = SimpleNamespace(monotonic=lambda: self.provider.clock)
            reader = Mock(wraps=source)

            def read(size):
                data = source.recv(size)
                self.provider.pause(1.9995)
                return data

            reader.recv.side_effect = read
            writer = Mock(wraps=target)

            def write(data):
                target.sendall(data)
                self.provider.pause(1)

            writer.sendall.side_effect = write
            with patch("route.time", clock):
                relay(reader, writer, 2)
            self.assertEqual(worker.recv(4), b"data")
            self.assertAlmostEqual(target.gettimeout(), 0.0005, places=6)

    def test_local_worker_rejects_late_process_confirmation(self):
        project = SystemdProject({"project": "library", "timeout_seconds": 2})
        clock = SimpleNamespace(monotonic=lambda: self.provider.clock)

        def systemctl(args, **kwargs):
            if args[2] == "show":
                self.provider.pause(kwargs["timeout"])
            return subprocess.CompletedProcess(args, 0, stdout="ActiveState=active\nMainPID=52\n")

        with patch("route.time", clock), patch("route.subprocess.run", side_effect=systemctl):
            with self.assertRaisesRegex(LifecycleError, "deadline expired"):
                project.operate("ensure", "local")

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

    def test_crl_option_accepts_only_json_booleans(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "route.json"
            path.touch(mode=0o600)
            settings = dict(preferred_worker="local", port=7443, idle_seconds=5,
                            ready_timeout_seconds=2, max_connections=4, connection_seconds=5,
                            server_name="localhost", ca_file="ca.pem",
                            probe_token_file="token", probe_credential="probe")
            for option in ("check_server_crl", "check_server_crl_chain"):
                for flag in (True, False, None, 0, 1, "true", "false", [], {}):
                    with self.subTest(option=option, flag=flag):
                        path.write_text(json.dumps(dict(settings, **{option: flag})))
                        if type(flag) is bool:
                            self.assertIs(settings_from(path, ["local"])[option], flag)
                        else:
                            with self.assertRaisesRegex(LifecycleError, option):
                                settings_from(path, ["local"])

    def test_probe_retains_crl_policy_until_ready_and_checks_volume(self):
        class Refusal(Exception):
            pass

        client = Mock()
        sdk = SimpleNamespace(Client=client, ConnectError=Refusal,
                              ResponseUnknownError=Refusal, ServerError=Refusal)
        with tempfile.TemporaryDirectory() as directory, patch.dict(sys.modules, {"emda_db": sdk}):
            token = Path(directory) / "token"
            token.touch(mode=0o600)
            token.write_text("ab" * 32)
            settings = dict(server_name="localhost", ca_file="ca.pem",
                            probe_token_file=str(token), probe_credential="probe")
            endpoint = ("127.0.0.1", 7443)
            ready = dict(storage="open", max_volume_bytes=64)
            client.return_value.project_status.return_value = ready
            for legacy in (settings, dict(settings, check_server_crl=False)):
                self.assertTrue(readiness_probe("library", 64, legacy)(endpoint, 2))
                self.assertNotIn("check_server_crl", client.call_args.kwargs)
                self.assertNotIn("check_server_crl_chain", client.call_args.kwargs)

            strict = readiness_probe("library", 64, dict(settings, check_server_crl_chain=True))
            self.assertTrue(strict(endpoint, 2))
            self.assertIs(client.call_args.kwargs["check_server_crl_chain"], True)
            client.reset_mock()
            client.side_effect = TypeError("unsupported SDK keyword")
            with self.assertRaises(TypeError):
                strict(endpoint, 2)
            self.assertEqual(client.call_count, 1)
            client.side_effect = None

            client.reset_mock()
            healthy = readiness_probe("library", 64, dict(settings, check_server_crl=True))
            route = self.route(7443, healthy)
            client.return_value.project_status.side_effect = [
                Refusal(), Refusal(), dict(ready, storage="closed"),
                dict(ready, max_volume_bytes=65), dict(ready, max_volume_bytes=True), ready,
            ]
            with self.assertRaisesRegex(LifecycleError, "readiness expired"):
                route.open_endpoint()
            self.assertIsNone(route.endpoint)
            self.assertEqual(route.observation()["state"], "retry")
            self.assertEqual(client.call_count, 2)
            self.assertFalse(healthy(endpoint, 2))
            self.assertFalse(healthy(endpoint, 2))
            self.assertFalse(healthy(endpoint, 2))
            self.assertTrue(healthy(endpoint, 2))
            self.assertEqual(client.call_count, 6)
            for call in client.call_args_list:
                self.assertIs(call.kwargs["check_server_crl"], True)
                self.assertEqual(call.kwargs["ca_file"], "ca.pem")
            client.reset_mock()
            client.side_effect = TypeError("unsupported SDK keyword")
            with self.assertRaises(TypeError):
                healthy(endpoint, 1)
            self.assertEqual(client.call_count, 1)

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
