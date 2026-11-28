from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import HTTPServer
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "harbor"))
from alert_inbox import open_inbox, receiver


class AlertInboxTests(unittest.TestCase):
    def test_retries_remain_one_event_and_resolution_is_durable(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "inbox.sqlite3"
            token = b"test-token-value-for-real-requests-01"
            database = open_inbox(path)
            self.addCleanup(database.close)
            with patch("socket.getfqdn", return_value="localhost"):
                server = HTTPServer(("127.0.0.1", 0), receiver(database, token))
            server.timeout = 3
            payload = {"alerts": [{
                "fingerprint": "ab0123456789cdef", "startsAt": "2026-11-29T12:00:00Z",
                "status": "firing", "labels": {
                    "alertname": "HarborCheckpointUnhealthy", "project": "library",
                },
            }]}

            def post(message, credentials):
                request = Request(f"http://127.0.0.1:{server.server_port}/notify",
                                  data=json.dumps(message).encode(),
                                  headers={"Authorization": "Bearer " + credentials.decode()})
                try:
                    with urlopen(request, timeout=3) as reply:
                        return reply.status
                except HTTPError as reply:
                    return reply.code

            with server, ThreadPoolExecutor(max_workers=1) as executor:
                def call(message, credentials=token):
                    result = executor.submit(post, message, credentials)
                    server.handle_request()
                    return result.result(3)

                self.assertEqual(call(payload, b"wrong-secret"), 403)
                self.assertEqual(call(payload | {"truncatedAlerts": 1}), 400)
                self.assertEqual(call(payload), 204)
                self.assertEqual(call(payload), 204)
                payload["alerts"][0]["status"] = "resolved"
                self.assertEqual(call(payload), 204)
            with closing(open_inbox(path)) as reopened:
                self.assertEqual(reopened.execute(
                    "SELECT fingerprint, status FROM notifications ORDER BY received_at"
                ).fetchall(), [("ab0123456789cdef", "firing"), ("ab0123456789cdef", "resolved")])
