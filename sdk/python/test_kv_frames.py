"""Exercise the SDK codecs and session framing without a server."""
from concurrent.futures import ThreadPoolExecutor
import json
import struct
import unittest
from unittest.mock import patch

import emda_db as sdk


def frame(body):
    return struct.pack("!I", len(body)) + body


class Stream:
    def __init__(self, wire, chunk=1):
        self.wire = wire
        self.chunk = chunk
        self.timeouts = []
        self.sent = []
        self.closed = False

    def sendall(self, data):
        self.sent.append(data)

    def recv_into(self, target):
        size = min(len(target), self.chunk, len(self.wire))
        target[:size] = self.wire[:size]
        self.wire = self.wire[size:]
        return size

    def settimeout(self, value):
        self.timeouts.append(value)

    def close(self):
        self.closed = True


class FrameTest(unittest.TestCase):
    def client(self, index=1):
        with patch.object(sdk, "_tls_context"):
            return sdk.Client(host="127.0.0.1", port=7443, server_name="localhost",
                              project=f"project-{index}", credential=f"operator-{index}",
                              token=f"{index:064x}", ca_file="unused")

    def test_crl_policy_requires_explicit_boolean(self):
        options = dict(host="127.0.0.1", port=7443, server_name="localhost",
                       project="app", credential="reader", token="a" * 64, ca_file="unused")
        with patch.object(sdk, "_tls_context") as context:
            for invalid in (None, 0, 1, "", "false", "true"):
                with self.subTest(invalid=invalid), self.assertRaises(TypeError):
                    sdk.Client(**options, check_server_crl=invalid)
                with self.subTest(invalid_chain=invalid), self.assertRaises(TypeError):
                    sdk.Client(**options, check_server_crl_chain=invalid)
            context.assert_not_called()
            sdk.Client(**options)
            self.assertIs(context.call_args.kwargs["check_server_crl"], False)

    def test_concurrent_clients_match_independent_json_frames(self):
        clients = [self.client(i) for i in range(4)]

        def encode(i):
            index = i % len(clients)
            operation = dict(op="kv_get", key=f'{i}/🐈\n"\\\x00')
            layout = "shard-1" if i % 3 else None
            expected = dict(version=1, project=f"project-{index}", credential=f"operator-{index}",
                            token=f"{index:064x}", operation=operation)
            if layout:
                expected["kv_layout"] = layout
            wire = frame(json.dumps(expected, ensure_ascii=False, separators=(",", ":")).encode())
            self.assertEqual(clients[index]._encode_request(operation, layout), wire)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(encode, range(200)))

    def test_invalid_operations_never_sent_and_next_frame_is_clean(self):
        wire = Stream(frame(b'{"ok":true,"result":null}'))
        client = self.client()
        cyclic = []
        cyclic.append(cyclic)
        with sdk.Session(client, wire) as session:
            for invalid in (float("nan"), float("inf"), "\ud800", "x" * sdk.MAX_FRAME_BYTES, cyclic):
                with self.assertRaises(ValueError):
                    session.request({"op": "bad", "value": invalid})
            self.assertEqual(wire.sent, [])
            with patch.object(client, "_encode_request", wraps=client._encode_request) as encode:
                self.assertIsNone(session.kv_get("after"))
                encode.assert_called_once_with({"op": "kv_get", "key": "after"}, None)
            self.assertEqual(len(wire.sent), 1)

    def test_adjacent_replies_preserve_boundaries_and_json_fallback(self):
        data = (frame(b'{"ok":true,"result":null}') + frame(b'{"result": null, "ok":true}') +
                frame('{"ok":true,"result":"🐈"}'.encode()))
        for chunk in (1, 3, 4, 7, len(data)):
            wire = Stream(data, chunk)
            with sdk.Session(self.client(), wire) as session:
                self.assertIsNone(session.kv_put("key", b"x"))
                self.assertIsNone(session.kv_get("missing"))
                self.assertEqual(session.request({"op": "test"}), "🐈")
            self.assertEqual(wire.wire, b"")

    def test_canonical_get_and_raw_string_results(self):
        value = bytes(range(256)) * 256
        data = (frame(b'{"ok":true,"result":"' + value.hex().encode() + b'"}') +
                frame(b'{"ok":true,"result":"NotHex123"}'))
        wire = Stream(data, chunk=4096)
        with sdk.Session(self.client(), wire) as session:
            self.assertEqual(session.kv_get("key"), value)
            self.assertEqual(session.request({"op": "test"}), "NotHex123")
        self.assertEqual(wire.wire, b"")

    def test_string_envelopes_match_json_for_all_single_bytes_and_escapes(self):
        client = self.client()
        values = [bytes([i]) for i in range(256)]
        values.extend([b"", br"\u0031", br"\"", br"\\", "🐈".encode(),
                       b'","extra":"text', b'"}{"ok":true,"result":"'])
        for value in values:
            with self.subTest(value=value):
                body = b'{"ok":true,"result":"' + value + b'"}'
                wire = Stream(frame(body), chunk=7)
                with sdk.Session(client, wire) as session:
                    try:
                        expected = json.loads(body.decode("utf-8"))["result"]
                    except ValueError:
                        with self.assertRaises(sdk.ResponseUnknownError):
                            session.request({"op": "test"})
                        self.assertTrue(wire.closed)
                    else:
                        self.assertEqual(session.request({"op": "test"}), expected)
                        self.assertFalse(wire.closed)
                self.assertEqual(len(wire.sent), 1)

    def test_get_still_rejects_noncanonical_hex_without_retry(self):
        for invalid in (b"AA", b"a", b"gg", b"ab cd", b"ab" * 65535 + b"Z0"):
            wire = Stream(frame(b'{"ok":true,"result":"' + invalid + b'"}'), chunk=4096)
            with sdk.Session(self.client(), wire) as session:
                with self.assertRaises(sdk.ResponseUnknownError):
                    session.kv_get("key")
                self.assertTrue(wire.closed)
                with self.assertRaises(sdk.ConnectError):
                    session.kv_get("key")
            self.assertEqual(len(wire.sent), 1)

    def test_invalid_ack_closes_session_without_retry(self):
        ack = b'{"ok":true,"result":null}'
        for data in (frame(ack)[:-1], frame(ack + b"{}"), frame(ack + b"\xff"),
                     frame(b'{"ok":true,"result":0}'), frame(b'{"ok":true}')):
            wire = Stream(data)
            with sdk.Session(self.client(), wire) as session:
                with self.assertRaises(sdk.ResponseUnknownError):
                    session.kv_delete("key")
                self.assertTrue(wire.closed)
                with self.assertRaises(sdk.ConnectError):
                    session.kv_get("key")
                self.assertEqual(len(wire.sent), 1)

    def test_partial_frame_uses_one_absolute_deadline(self):
        wire = Stream(frame(b'{"ok":true,"result":null}'))
        with patch.object(sdk.time, "monotonic", side_effect=[10, 11, 12, 13]):
            with sdk.Session(self.client(), wire) as session:
                with self.assertRaises(sdk.ResponseUnknownError):
                    session.kv_get("key")
        self.assertEqual(wire.timeouts, [2, 1])
        self.assertEqual(len(wire.sent), 1)
        self.assertTrue(wire.closed)
