"""Compare persistent PUTs with independent protocol-v1 JSON serialization."""
from contextlib import nullcontext
import io
import json
import struct
import unittest
from unittest.mock import Mock, patch

import emda_db as sdk


def frame(body):
    return struct.pack("!I", len(body)) + body


class PutFrameTest(unittest.TestCase):
    def setUp(self):
        self.auth = dict(project='p/"🐈', credential="operator\\\n", token="01" * 32)
        with patch.object(sdk, "_tls_context"):
            self.client = sdk.Client(host="127.0.0.1", port=7443, server_name="localhost",
                                     ca_file="unused", **self.auth)

    def expected(self, operation, layout=None):
        envelope = dict(version=1, **self.auth, operation=operation)
        if layout is not None:
            envelope["kv_layout"] = layout
        return frame(json.dumps(envelope, ensure_ascii=False, allow_nan=False,
                                separators=(",", ":")).encode("utf-8"))

    def wire(self, reply=b'{"ok":true,"result":null}'):
        stream = Mock()
        stream.recv_into.side_effect = io.BytesIO(frame(reply)).readinto
        return stream

    def test_unicode_binary_and_layout_frames(self):
        key = '🐈/çığ\x00\n"\\,"value_hex":"'
        for size in (0, 64, 511, 512, 513, 1024, 4096, 65536, 65537):
            for layout in (None, "layout-1"):
                for kind in (bytes, bytearray):
                    with self.subTest(size=size, layout=layout, kind=kind):
                        value = kind(bytes(range(256)) * 257)[:size]
                        wire = self.wire()
                        with sdk.Session(self.client, wire) as session:
                            session.kv_put(key, value, kv_layout=layout)
                        op = dict(op="kv_put", key=key, value_hex=value.hex())
                        wire.sendall.assert_called_once_with(self.expected(op, layout))

    def test_one_shot_large_put_and_subclass_dispatch(self):
        key = '🐈/a"b'
        value = bytes(range(256)) * 16
        op = dict(op="kv_put", key=key, value_hex=value.hex())
        wire = self.wire()
        with patch.object(self.client, "_connect", return_value=nullcontext(wire)):
            self.assertIsNone(self.client.kv_put(key, value))
        wire.sendall.assert_called_once_with(self.expected(op))

        class CustomClient(sdk.Client):
            def request(self, operation, *, kv_layout=None):
                self.operation = operation

        client = object.__new__(CustomClient)
        client.kv_put(key, value)
        self.assertEqual(client.operation, op)

    def test_large_raw_put_unicode_error_includes_entire_document(self):
        op = dict(op="kv_put", key="\ud800", value_hex="af" * 512)
        with self.assertRaises(UnicodeEncodeError) as expected:
            self.expected(op)
        with self.assertRaises(UnicodeEncodeError) as actual:
            self.client._encode_request(op, None)
        self.assertEqual(actual.exception.args, expected.exception.args)

    def test_untrusted_raw_operations_retain_order_and_escaping(self):
        class Spoof(str):
            def encode(self, *args):
                raise AssertionError("subclass must use JSON encoding")

        for text in ('"},"injected":true,"x":"', "\\", "\x00", "🐈", "NOTHEX", "a" * 1024):
            value = "fa" * 512 + text
            for operation in (dict(op="kv_put", key="k", value_hex=value),
                              dict(op="kv_put", value_hex=value, key="k"),
                              dict(op="kv_put", key="k", value_hex=Spoof(value)),
                              dict(op="custom", key="k", value_hex=value)):
                expected = self.expected(operation)
                self.assertEqual(self.client._encode_request(operation, None), expected)
                self.assertEqual(self.expected(operation), expected)

    def test_frame_limit_and_invalid_inputs_do_not_consume_session(self):
        key = "🐈"
        overhead = len(self.expected(dict(op="kv_put", key=key, value_hex=""))) - 4
        key += "x" * (overhead % 2)
        value = bytes((sdk.MAX_FRAME_BYTES - overhead) // 2)
        wire = self.wire()
        with sdk.Session(self.client, wire) as session:
            with self.assertRaisesRegex(ValueError, "frame limit"):
                session.kv_put(key + "x", value)
            invalid = dict(op="kv_put", key="\ud800", value_hex=value.hex())
            with self.assertRaises(UnicodeEncodeError) as expected:
                self.expected(invalid)
            with self.assertRaises(UnicodeEncodeError) as actual:
                session.kv_put(invalid["key"], value)
            self.assertEqual(actual.exception.args, expected.exception.args)
            with self.assertRaises(ValueError):
                session.kv_put(key, value, kv_layout="bad layout")
            with self.assertRaises(TypeError):
                session.kv_put(key, memoryview(value))
            wire.sendall.assert_not_called()
            session.kv_put(key, value)
        sent = self.expected(dict(op="kv_put", key=key, value_hex=value.hex()))
        self.assertEqual(len(sent), sdk.MAX_FRAME_BYTES + 4)
        wire.sendall.assert_called_once_with(sent)

    def test_malformed_ack_retires_without_retry(self):
        wire = self.wire(b'{"ok":true,"result":false}')
        with sdk.Session(self.client, wire) as session:
            with self.assertRaises(sdk.ResponseUnknownError):
                session.kv_put("k", bytes(65536))
            with self.assertRaises(sdk.ConnectError):
                session.kv_put("k", bytes(65536))
        wire.sendall.assert_called_once()
        wire.close.assert_called_once()
