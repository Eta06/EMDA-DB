"""Receive and durably record authenticated Harbor Alertmanager notifications."""

import argparse
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
import ssl
import sys
import time


def events(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("alerts"), list):
        raise ValueError("Expected an Alertmanager notification")
    alerts = payload["alerts"]
    if payload.get("truncatedAlerts", 0) != 0 or not 1 <= len(alerts) <= 128:
        raise ValueError("Incomplete or oversized alert group")
    admitted = []
    for alert in alerts:
        if not isinstance(alert, dict) or not isinstance(alert.get("labels"), dict):
            raise ValueError("Invalid alert")
        labels = alert["labels"]
        fingerprint = alert.get("fingerprint")
        status, started = alert.get("status"), alert.get("startsAt")
        name, project = labels.get("alertname"), labels.get("project", "")
        if (not isinstance(fingerprint, str) or not re.fullmatch(r"[a-f0-9]{16}", fingerprint)
                or status not in ("firing", "resolved")
                or not isinstance(started, str) or not re.fullmatch(r"[0-9TZ:.+-]{20,64}", started)
                or not isinstance(name, str) or not re.fullmatch(r"Harbor[A-Za-z0-9]{1,64}", name)
                or not isinstance(project, str) or not re.fullmatch(r"[a-z0-9-]{0,48}", project)):
            raise ValueError("Invalid Harbor alert identity")
        admitted.append((fingerprint, status, started, name, project))
    return admitted


def open_inbox(path):
    database = sqlite3.connect(path)
    database.execute("PRAGMA synchronous = FULL")
    database.execute("PRAGMA max_page_count = 16384")
    database.execute("""
        CREATE TABLE IF NOT EXISTS notifications (
            fingerprint TEXT NOT NULL, status TEXT NOT NULL, starts_at TEXT NOT NULL,
            name TEXT NOT NULL, project TEXT NOT NULL, received_at INTEGER NOT NULL,
            PRIMARY KEY (fingerprint, status, starts_at)
        )
    """)
    database.commit()
    return database


def receiver(database, token):
    class Inbox(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(5)
            super().setup()

        def do_POST(self):
            authorization = self.headers.get("Authorization", "").encode("utf-8")
            if self.path != "/notify" or not hmac.compare_digest(authorization, b"Bearer " + token):
                self.send_error(403)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 128 * 1024:
                    self.send_error(413)
                    return
                raw = self.rfile.read(size)
                if len(raw) != size:
                    raise ValueError("Incomplete notification")
                batch = events(json.loads(raw))
            except (OSError, ValueError):
                self.send_error(400)
                return
            added = []
            try:
                with database:
                    for event in batch:
                        inserted = database.execute("""
                            INSERT OR IGNORE INTO notifications VALUES (?, ?, ?, ?, ?, ?)
                        """, (*event, time.time_ns()))
                        if inserted.rowcount:
                            added.append(event)
            except sqlite3.Error:
                self.send_error(503)
                return
            for fingerprint, status, _, name, project in added:
                print(json.dumps({"alert": name, "project": project, "status": status,
                                  "fingerprint": fingerprint}), flush=True)
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_args):
            pass

    return Inbox


class InboxServer(HTTPServer):
    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(5)
        return self.context.wrap_socket(connection, server_side=True), address


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("cert", type=Path)
    parser.add_argument("key", type=Path)
    parser.add_argument("token", type=Path)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    with args.token.open("rb") as file:
        token = file.read(513).strip()
    if not re.fullmatch(rb"[A-Za-z0-9_-]{32,128}", token) or not 1 <= args.port <= 65535:
        parser.error("invalid token or port")
    database = open_inbox(args.database)
    try:
        with InboxServer(("127.0.0.1", args.port), receiver(database, token)) as server:
            server.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server.context.minimum_version = ssl.TLSVersion.TLSv1_2
            server.context.load_cert_chain(args.cert, args.key)
            server.serve_forever()
    finally:
        database.close()


if __name__ == "__main__":
    sys.exit(main())
