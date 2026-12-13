"""Exercise Harbor's fixed project binding, audit path and real TLS controls."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from harbor_live import Console, Handler, Operator, Client, open_audit
from emda_db import ResponseUnknownError, ServerError
from test_emda_db import ready_port


class Controls(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "audit"
        self.audit = open_audit(self.path)
        self.addCleanup(self.audit.close)
        self.client = Mock()
        self.client.project_status.return_value = {"storage": "closed"}
        log = dict(records_file_bytes=0, records_allocated_bytes=0, log_limit_bytes=65536)
        self.client.project_usage.return_value = dict(data=log, sql=log, volume=None, worker=None)
        self.operator = Operator(self.client, "alpha", "admin", self.audit)
        self.server = Console(self.operator)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def post(self, body, **override):
        conn = http.client.HTTPConnection(self.server.authority, timeout=5)
        headers = {"Authorization": "Bearer " + self.server.capability,
                   "Origin": "http://" + self.server.authority,
                   "Content-Type": "application/json"}
        try:
            conn.request("POST", "/control", json.dumps(body), headers | override)
            reply = conn.getresponse()
            self.assertEqual(reply.getheader("Cache-Control"), "no-store")
            return reply.status, json.loads(reply.read())
        finally:
            conn.close()

    def test_scope_and_credentials(self):
        for headers in (dict(Origin="null"), dict(Host="localhost"), dict(Authorization="Bearer a")):
            self.assertEqual(self.post(dict(action="wake"), **headers)[0], 403)
        for body in (dict(project="beta", action="refresh"), dict(action="sql"),
                     dict(action="reclaim"), dict(action="reclaim", confirmation="beta"),
                     dict(action="reclaim", confirmation="alpha", grant_bytes=1)):
            self.assertEqual(self.post(body)[0], 400)
        self.assertFalse(self.client.mock_calls)
        self.assertEqual(self.path.stat().st_size, 0)
        code, data = self.post(dict(action="refresh"))
        self.assertEqual(code, 200)
        self.assertEqual(data["result"]["project"], "alpha")
        self.assertNotIn(self.server.capability, json.dumps(data))

    def test_private_assets(self):
        for url, expected in (("/", 200), ("/live.js", 200), ("/assets/LICENSES.txt", 200),
                              ("/assets/other.txt", 404), ("/../LICENSE", 404), ("/tests/browser.py", 404)):
            conn = http.client.HTTPConnection(self.server.authority, timeout=3)
            try:
                conn.request("GET", url)
                reply = conn.getresponse()
                data = reply.read()
                self.assertEqual(reply.status, expected)
                self.assertNotIn(self.server.capability.encode(), data)
                if url == "/assets/LICENSES.txt":
                    self.assertEqual(reply.getheader("Content-Type"), "text/plain; charset=utf-8")
                    self.assertEqual(data, (ROOT / "apps/harbor/assets/LICENSES.txt").read_bytes())
                if url == "/":
                    self.assertIn("frame-ancestors 'none'", reply.getheader("Content-Security-Policy"))
                    self.assertIn(b"connect-src 'self'", data)
                    self.assertLess(data.index(b"live.js"), data.index(b"harbor.js"))
            finally:
                conn.close()

    def test_audit_and_ambiguity(self):
        self.client.request.side_effect = ResponseUnknownError("private detail")
        body = dict(action="reclaim", confirmation="alpha")
        self.assertEqual(self.post(body)[1], {"ok": False, "error": "outcome_unknown"})
        self.client.request.assert_called_once_with({"op": "economy_reclaim", "grant_bytes": 0})
        self.assertNotIn("private detail", self.path.read_text())
        logs = [json.loads(row) for row in self.path.read_text().splitlines()]
        self.assertEqual([row["outcome"] for row in logs], ["started", "outcome_unknown"])
        self.assertEqual(logs[0]["request_id"], logs[1]["request_id"])
        self.assertEqual(self.post(body)[1]["error"], "outcome_unknown")
        self.assertEqual(self.client.request.call_count, 1)
        self.assertEqual(self.post(dict(action="refresh"))[0], 200)
        self.operator.audit = Mock()
        self.operator.audit.write.side_effect = OSError()
        self.assertEqual(self.post(body)[1]["error"], "audit_unavailable")
        self.assertEqual(self.client.request.call_count, 1)

    def test_invalid_mutation_success_is_ambiguous(self):
        report = dict(old_bytes=20, new_bound_bytes=12, new_bytes=10, live_keys=1, folded_runs=0)
        cases = [
            (dict(action="wake"), self.client.project_wake,
             [None, {}, [], {"storage": "closed"}, {"storage": "open", "extra": "private"}]),
            (dict(action="reclaim", confirmation="alpha"), self.client.request,
             [[], {"old_bytes": 20, "new_bytes": 10}, report | {"live_keys": True},
              report | {"folded_runs": -1}, report | {"old_bytes": 2**53},
              report | {"new_bound_bytes": 9}, report | {"new_bytes": 1.5}]),
        ]
        for body, method, invalid in cases:
            for value in invalid:
                with self.subTest(value=value):
                    method.reset_mock()
                    method.return_value = value
                    self.assertEqual(self.post(body), (502, {"ok": False, "error": "outcome_unknown"}))
                    self.assertEqual(self.post(body)[0], 409)
                    method.assert_called_once()
                    self.assertEqual(self.post(dict(action="refresh"))[0], 200)
        outcomes = [json.loads(row)["outcome"] for row in self.path.read_text().splitlines()]
        self.assertEqual(outcomes, ["started", "outcome_unknown"] * sum(len(c[2]) for c in cases))
        self.assertNotIn("private", self.path.read_text())

    def test_malformed_refresh_cannot_clear_ambiguity(self):
        body = dict(action="wake")
        self.client.project_wake.return_value = {}
        self.assertEqual(self.post(body)[1]["error"], "outcome_unknown")
        usage = self.client.project_usage.return_value
        self.client.project_usage.side_effect = [usage, {}, usage | {"data": {}}, usage]
        self.client.project_status.side_effect = [{"storage": state} for state in ("bad", "closed", "open", "open")]
        for _ in range(3):
            self.assertEqual(self.post(dict(action="refresh"))[0], 502)
            self.assertEqual(self.post(body)[1]["error"], "outcome_unknown")
        self.client.project_wake.assert_called_once()
        self.assertEqual(self.post(dict(action="refresh"))[0], 200)
        self.assertFalse(self.operator.needs_refresh)

    def test_no_parallel_submission(self):
        with self.operator.gate:
            self.assertEqual(self.post({"action":"wake"})[1]["error"], "busy")
        self.client.project_wake.assert_not_called()
        self.client.project_wake.side_effect = ServerError("forbidden")
        self.assertEqual(self.post({"action":"wake"})[1]["error"], "forbidden")

    def test_unsafe_audit_file(self):
        link = self.root / "link"
        link.symlink_to(self.path)
        with self.assertRaises(OSError):
            open_audit(link)
        self.path.chmod(0o644)
        with self.assertRaises(ValueError):
            open_audit(self.path)

    @unittest.skipUnless(os.environ.get("EMDA_SERVER") and sys.version_info >= (3, 15),
                         "set EMDA_SERVER and use Python 3.15 for the real TLS drill")
    def test_tls(self):
        root = self.root
        cert, key, config = root / "cert", root / "key", root / "config"
        tls = root / "tls.cnf"
        tls.write_text("[req]\ndistinguished_name=dn\nprompt=no\nx509_extensions=ext\n"
                       "[dn]\nCN=localhost\n[ext]\nsubjectAltName=DNS:localhost\n"
                       "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                       "extendedKeyUsage=serverAuth\n")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-config", tls, "-keyout", key, "-out", cert], check=True, capture_output=True)
        (root / "data").mkdir(mode=0o700)
        tokens = {name: secrets.token_hex(32) for name in ("alpha", "beta")}
        projects = [dict(id=name, max_in_flight=4, max_live_keys_per_store=128,
                         economy_data_bytes=16777216, idle_timeout_ms=1000,
                         data_log_bytes=65536, sql_log_bytes=65536,
                         credentials=[dict(id="admin", role="admin", expires_unix_seconds=4102444800,
                                           token_sha256=hashlib.sha256(bytes.fromhex(token)).hexdigest())])
                    for name, token in tokens.items()]
        config.write_text(json.dumps(dict(bind="127.0.0.1:0", data_root=str(root / "data"),
                                          tls_cert=str(cert), tls_key=str(key), max_connections=8,
                                          timeout_ms=3000, projects=projects)))
        with subprocess.Popen([os.environ["EMDA_SERVER"], config], stdout=subprocess.PIPE, text=True) as process:
            try:
                port = ready_port(process)
                def connect(name):
                    return Client(host="127.0.0.1", port=port, server_name="localhost", project=name,
                                  credential="admin", token=tokens[name], ca_file=cert)
                self.operator.client = client = connect("alpha")
                other = connect("beta")
                self.assertEqual(self.post(dict(action="refresh"))[1]["result"]["status"]["storage"], "closed")
                self.assertEqual(self.post(dict(action="wake"))[1]["result"]["storage"], "open")
                self.assertEqual(client.project_status()["storage"], "open")
                for i in range(16):
                    client.kv_put("key", bytes([i]) * 1024)
                result = self.post(dict(action="reclaim", confirmation="alpha"))[1]["result"]
                self.assertLess(result["new_bytes"], result["old_bytes"])
                self.assertEqual(client.kv_get("key"), bytes([15]) * 1024)
                self.assertEqual(other.project_status()["storage"], "closed")
                self.assertNotIn(tokens["alpha"], self.path.read_text())
                if os.environ.get("HARBOR_BROWSER") == "1":
                    self.check_browser(client, other, tokens["alpha"])
            finally:
                process.terminate()
                process.wait(timeout=8)
            self.assertEqual(process.returncode, 0)

    def check_browser(self, client, other, token):
        """Use the shipped JS, a live loopback process and the real TLS service."""
        from playwright.sync_api import sync_playwright
        import time

        for n in range(24):
            client.kv_put("key", bytes([n]) * 2048)
        deadline = time.monotonic() + 6
        while client.project_status()["storage"] != "closed":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        before = client.project_usage()["economy_data"]["used_bytes"]
        url = "http://" + self.server.authority + "/"
        failures = []
        with sync_playwright() as driver:
            engine = os.environ.get("HARBOR_ENGINE", "chromium")
            self.assertIn(engine, ("chromium", "firefox", "webkit"))
            executable = os.environ.get("CHROME_BIN") if engine == "chromium" else None
            browser = getattr(driver, engine).launch(executable_path=executable)
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 900})
                page.set_default_timeout(6000)
                page.on("pageerror", lambda exc: failures.append(str(exc)))
                page.on("request", lambda req: failures.append("external request")
                        if not req.url.startswith(url) else None)
                page.goto(url + "#" + self.server.capability)
                page.locator('#live-storage-status[data-storage-state="closed"]').wait_for()
                self.assertEqual(page.url, url)
                self.assertEqual(page.locator("#live-project-name").inner_text(), "alpha")
                self.assertNotIn(token, page.content())
                self.assertEqual(page.locator("#import-trigger-btn").count(), 0)
                page.locator("#live-wake-btn").click()
                page.locator('#live-storage-status[data-storage-state="open"]').wait_for()
                page.locator("#live-reclaim-btn").click()
                field = page.locator("#reclaim-confirm-input")
                field.fill("beta")
                self.assertTrue(page.locator("#reclaim-confirm-btn").is_disabled())
                field.fill("alpha")
                page.locator("#reclaim-confirm-btn").click()
                page.locator("#reclaim-dialog").wait_for(state="hidden")
                page.locator("#live-feedback").wait_for()
                page.wait_for_function("!document.querySelector('#live-refresh-btn').disabled")
                self.assertLess(client.project_usage()["economy_data"]["used_bytes"], before)
                self.assertEqual(client.kv_get("key"), bytes([23]) * 2048)
                self.assertEqual(other.project_status()["storage"], "closed")
                self.check_lost_reclaim(page, client)
                self.assertEqual(other.project_status()["storage"], "closed")
                self.assertEqual(page.evaluate("sessionStorage.length"), 0)
                self.assertNotIn(self.server.capability, page.evaluate("JSON.stringify(localStorage)"))
                self.assertEqual(failures, [])
                self.assertEqual([json.loads(line)["action"] for line in self.path.read_text().splitlines()],
                                 ["wake", "wake", "reclaim", "reclaim"] * 2 + ["reclaim", "reclaim"])
            finally:
                browser.close()

    def check_lost_reclaim(self, page, client):
        """Lose a completed reclaim reply between the loopback console and browser."""
        for n in range(12):
            client.kv_put("key", bytes([n]) * 1024)
        before = client.project_usage()["economy_data"]["used_bytes"]
        dropped = []
        actions = []
        page.on("request", lambda req: actions.append(req.post_data_json["action"])
                if req.method == "POST" and req.url.endswith("/control") else None)

        class LoseReply(Handler):
            def reply(self, code, data, mime="application/json"):
                if self.path == "/control" and code == 200:
                    result = json.loads(data)["result"]
                    if ((not dropped and "new_bytes" in result)
                            or (len(dropped) == 1 and "usage" in result)):
                        # The real TLS operation and its audit fsync already succeeded.
                        dropped.append(result)
                        self.close_connection = True
                        return
                return super().reply(code, data, mime)

        self.server.RequestHandlerClass = LoseReply
        page.locator("#live-reclaim-btn").click()
        page.locator("#reclaim-confirm-input").fill("alpha")
        page.locator("#reclaim-confirm-btn").click()
        page.locator("#live-caution-refresh-btn:focus").wait_for()
        self.assertEqual(page.locator("#live-outcome-unknown-code").inner_text(), "outcome_unknown")
        self.assertTrue(page.locator("#live-wake-btn").is_disabled())
        self.assertTrue(page.locator("#live-reclaim-btn").is_disabled())
        self.assertEqual(len(dropped), 1)
        self.assertLess(dropped[0]["new_bytes"], before)
        self.assertEqual(actions, ["reclaim"])

        # Also lose the first manual refresh reply. A failed read must
        # leave the warning and both mutation locks in place.
        page.locator("#live-caution-refresh-btn").click()
        page.locator('#live-workspace[data-stale="true"]').wait_for()
        page.locator('#live-feedback[role="alert"]').wait_for()
        self.assertTrue(page.locator("#live-outcome-unknown").is_visible())
        self.assertTrue(page.locator("#live-wake-btn").is_disabled())
        self.assertTrue(page.locator("#live-reclaim-btn").is_disabled())
        self.assertEqual(len(dropped), 2)
        self.assertEqual(actions, ["reclaim", "refresh"])

        page.locator("#live-caution-refresh-btn").click()
        page.locator("#live-outcome-unknown").wait_for(state="hidden")
        page.locator('#live-workspace[data-stale="false"]').wait_for()
        self.assertEqual(actions, ["reclaim", "refresh", "refresh"])
        page.locator("#live-reclaim-btn:enabled").wait_for()
        self.assertEqual(client.project_usage()["economy_data"]["used_bytes"], dropped[0]["new_bytes"])
        self.assertEqual(client.kv_get("key"), bytes([11]) * 1024)
        rows = [json.loads(line) for line in self.path.read_text().splitlines()[-2:]]
        self.assertEqual([r["outcome"] for r in rows], ["started", "completed"])
        self.assertEqual(rows[0]["request_id"], rows[1]["request_id"])
