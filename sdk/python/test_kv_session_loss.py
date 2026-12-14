"""Reconcile uncertain persistent PUTs on both sides of a real TLS commit."""
import struct
import unittest
from unittest.mock import patch

from emda_db import ConnectError, ResponseUnknownError
from test_conditional_kv import _PROFILES, _ServerFixture


class LostReply:
    """Consume one complete TLS acknowledgement but expose EOF to the SDK."""

    def __init__(self, stream):
        self.stream = stream
        self.sends = 0
        self.ack = None

    def settimeout(self, timeout):
        self.stream.settimeout(timeout)

    def sendall(self, frame):
        self.sends += 1
        self.stream.sendall(frame)

    def recv_into(self, buffer):
        if self.ack is not None:
            raise AssertionError("unexpected second response read")
        with self.stream.makefile("rb") as reader:
            size, = struct.unpack("!I", reader.read(4))
            if size > 256:
                raise AssertionError("oversized PUT acknowledgement")
            self.ack = reader.read(size)
        return 0

    def close(self):
        self.stream.close()


class SessionLossTest(unittest.TestCase):
    def assert_retired(self, client, session, operation):
        with patch.object(client, "_connect", side_effect=AssertionError("unexpected reconnect")):
            with self.assertRaises(ResponseUnknownError):
                operation()
            with self.assertRaises(ConnectError):
                session.kv_get("probe")

    def test_idle_close_and_lost_ack_reconcile_after_restart(self):
        with _ServerFixture() as fx:
            for profile in _PROFILES:
                with self.subTest(profile=profile):
                    client = fx.client(profile, "admin")
                    with client.open_session() as session:
                        session.kv_put("probe", b"original")
                        # Observe the server's idle close without racing a sleep.
                        session._stream.settimeout(5)
                        self.assertEqual(session._stream.recv(1), b"")
                        self.assert_retired(client, session,
                                            lambda: session.kv_put("probe", b"x" * 1024))
                    self.assertEqual(client.kv_get("probe"), b"original")

                    for size in (64, 1024):
                        key = f"lost/{size}"
                        value = bytes(range(64)) * (size // 64)
                        with client.open_session() as session:
                            self.assertIsNone(session.kv_get(key))
                            lost = LostReply(session._stream)
                            session._stream = lost
                            self.assert_retired(client, session, lambda: session.kv_put(key, value))
                            self.assertEqual(lost.sends, 1)
                            self.assertEqual(lost.ack, b'{"ok":true,"result":null}')
                            self.assertEqual(lost.stream.fileno(), -1)
                        self.assertEqual(client.kv_get(key), value)

            self.assertEqual(fx.restart(), 0)
            for profile in _PROFILES:
                with fx.client(profile, "admin").open_session() as session:
                    self.assertEqual(session.kv_get_many(["probe", "lost/64", "lost/1024"]),
                                     [b"original", bytes(range(64)), bytes(range(64)) * 16])
