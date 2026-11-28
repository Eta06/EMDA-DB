import base64
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

HARBOR = Path(__file__).resolve().parents[2] / "deploy" / "harbor"
sys.path.insert(0, str(HARBOR))
from ceph_nbd_fence import retire
from term_provider import backend_command
from ebs_lifecycle import LifecycleError


SYSTEM = "/redfish/v1/Systems/gateway"
RESET = SYSTEM + "/Actions/ComputerSystem.Reset"
UUID = "d89cdee0-9080-4fdc-964b-1a03b02b0bc6"
REQUEST = {"action": "power_off", "project": "library", "worker": "alpha",
           "epoch": 4, "previous": None}
PROOF = {"epoch": 4, "owner": "alpha", "active": False}


class TestRedfishFence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.cert = cls.root / "server.pem"
        cls.key = cls.root / "tls.key"
        subprocess.run([
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
            "-keyout", cls.key, "-out", cls.cert,
        ], capture_output=True, check=True)

    def setUp(self):
        self.state = {"@odata.id": SYSTEM, "UUID": UUID.upper(), "SystemType": "Physical",
                      "PowerRestorePolicy": "AlwaysOff", "PowerState": "On",
                      "Actions": {"#ComputerSystem.Reset": {
                          "target": RESET, "ResetType@Redfish.AllowableValues": ["ForceOff", "On"],
                      }}}
        self.samples = deque()
        self.requests = []
        self.reset_powers_off = True
        self.drop_reset_reply = False
        self.redirect = False
        self.duplicate_power_state = False
        self.auth = "Basic " + base64.b64encode(b"fence:private-test-password").decode()
        fixture = self

        class Bmc(BaseHTTPRequestHandler):
            def do_GET(self):
                fixture.requests.append((self.command, self.path))
                if not self.authorized(SYSTEM):
                    return
                if fixture.redirect:
                    self.send_response(302)
                    self.send_header("Location", "https://127.0.0.1:1/next")
                    self.end_headers()
                    return
                state = dict(fixture.state)
                if fixture.samples:
                    state["PowerState"] = fixture.samples.popleft()
                self.send_response(200)
                self.end_headers()
                payload = json.dumps(state).encode()
                if fixture.duplicate_power_state:
                    payload = payload[:-1] + b', "PowerState": "Off"}'
                self.wfile.write(payload)

            def do_POST(self):
                fixture.requests.append((self.command, self.path))
                if not self.authorized(RESET):
                    return
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fixture.requests.append(body)
                if body != {"ResetType": "ForceOff"}:
                    self.send_error(400)
                    return
                if fixture.reset_powers_off:
                    fixture.state["PowerState"] = "Off"
                if fixture.drop_reset_reply:
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.close_connection = True
                    return
                self.send_response(202)
                self.end_headers()

            def authorized(self, path):
                if self.path == path and self.headers["Authorization"] == fixture.auth:
                    return True
                self.send_error(403)
                return False

            def log_message(self, *_args):
                pass

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.cert, self.key)
        with patch("socket.getfqdn", return_value="localhost"):
            server = ThreadingHTTPServer(("127.0.0.1", 0), Bmc)
        self.addCleanup(server.server_close)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        credentials = self.directory / "credentials.json"
        credentials.write_text('{"username":"fence","password":"private-test-password"}')
        credentials.chmod(0o600)
        self.config = self.directory / "config.json"
        self.config.touch(mode=0o600)
        self.settings = {"project": "library", "workers": {"alpha": {
            "origin": f"https://127.0.0.1:{server.server_port}",
            "system": SYSTEM, "uuid": UUID, "ca_file": str(self.cert),
            "credentials_file": str(credentials),
        }}}
        self.write_config()

    def write_config(self):
        self.config.write_text(json.dumps(self.settings))

    def run_fence(self, request=REQUEST, timeout=3):
        return subprocess.run([sys.executable, HARBOR / "redfish_host_fencer.py", self.config,
                               "--timeout", str(timeout)], input=json.dumps(request),
                              text=True, capture_output=True, timeout=5)

    def test_lost_shutdown_reply_is_reconciled_by_authenticated_readback(self):
        self.drop_reset_reply = True
        self.samples.extend(["On", "PoweringOff", "Off", "PoweringOn", "Off", "Off"])
        result = self.run_fence()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), PROOF)
        self.assertEqual(self.requests.count(("GET", SYSTEM)), 6)
        self.assertEqual(self.requests.count(("POST", RESET)), 1)
        result = self.run_fence()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), PROOF)
        self.assertEqual(self.requests.count(("POST", RESET)), 1)

    def test_gate_waits_for_power_off_before_ceph_session_blocklisting(self):
        wrapper = self.directory / "fencer"
        wrapper.write_text(
            f"#!/bin/sh\nexec \"{sys.executable}\" \"{HARBOR / 'redfish_host_fencer.py'}\" "
            f"\"{self.config}\" --timeout 1\n",
        )
        wrapper.chmod(0o700)
        backend = backend_command(wrapper)
        device = Mock()
        address = "127.0.0.41:0/53"
        device.watcher.side_effect = [address, None]
        settings = {"project": "library", "fsid": UUID, "image_id": "abcd"}
        request = {**REQUEST, "action": "retire"}
        self.reset_powers_off = False
        with self.assertRaises(LifecycleError):
            retire(self.directory, settings, request, device,
                   lambda req, guard: backend(req, 3, guard))
        device.blocklist.assert_not_called()
        self.reset_powers_off = True
        self.assertEqual(retire(self.directory, settings, request, device,
                                lambda req, guard: backend(req, 3, guard)), PROOF)
        device.blocklist.assert_called_once_with(address)

    def test_wrong_system_policy_or_redirect_cannot_trigger_a_reset(self):
        for field, value in (("UUID", "00000000-0000-0000-0000-000000000001"),
                             ("PowerRestorePolicy", "AlwaysOn"), ("SystemType", "Virtual"),
                             ("Actions", {"#ComputerSystem.Reset": {"target": SYSTEM}})):
            with self.subTest(field=field):
                original = self.state[field]
                self.state[field] = value
                self.assert_rejected(self.run_fence())
                self.state[field] = original
        self.redirect = True
        self.assert_rejected(self.run_fence())
        self.redirect = False
        self.duplicate_power_state = True
        self.assert_rejected(self.run_fence())
        self.assertNotIn(("POST", RESET), self.requests)

    def test_wrong_worker_or_tls_identity_never_reaches_the_bmc(self):
        self.assert_rejected(self.run_fence({**REQUEST, "worker": "beta"}))
        self.settings["workers"]["alpha"]["origin"] = (
            self.settings["workers"]["alpha"]["origin"].replace("127.0.0.1", "localhost")
        )
        self.write_config()
        self.assert_rejected(self.run_fence())
        self.assertEqual(self.requests, [])

    def assert_rejected(self, result):
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("private-test-password", result.stderr)
