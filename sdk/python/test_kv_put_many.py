"""Offline unit tests for kv_put_many on Client and Session."""

import json
import struct
import unittest
from unittest.mock import patch

from emda_db import (
    Client,
    ConnectError,
    MAX_FRAME_BYTES,
    PROTOCOL_VERSION,
    PartitionedProject,
    ResponseUnknownError,
    ServerError,
    Session,
    ShardedKv,
)

_TOKEN = "ab" * 32


def _frame_json(payload):
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    return struct.pack("!I", len(body)) + body


def _frame_raw(body):
    return struct.pack("!I", len(body)) + body


def _parse_frame(data):
    if len(data) < 4:
        raise AssertionError("truncated request frame header")
    (length,) = struct.unpack("!I", data[:4])
    if len(data) != 4 + length:
        raise AssertionError(f"expected {4 + length} bytes, got {len(data)}")
    return json.loads(data[4:].decode("utf-8"))


class _StubStream:
    """In-memory framed socket stub matching Client/_exchange/Session calls."""

    def __init__(self, handler, *, session=False, chunk=None):
        self._handler = handler
        self._session = session
        self._chunk = chunk
        self._incoming = bytearray()
        self.sent_frames = []
        self.closed = False
        self.timeouts = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def settimeout(self, value):
        self.timeouts.append(value)

    def sendall(self, data):
        if self.closed:
            raise OSError("stub stream closed")
        raw = bytes(data)
        self.sent_frames.append(raw)
        envelope = _parse_frame(raw)
        reply = self._handler(envelope, self._session)
        if isinstance(reply, BaseException):
            raise reply
        self._incoming.extend(reply)

    def recv_into(self, view):
        if self.closed or not self._incoming:
            return 0
        limit = len(view) if self._chunk is None else min(len(view), self._chunk)
        count = min(limit, len(self._incoming))
        view[:count] = self._incoming[:count]
        del self._incoming[:count]
        return count

    def close(self):
        self.closed = True


class _StubClient(Client):
    """Real Client subclass with _connect replaced by an in-memory stub."""

    def __init__(self, handler, *, connect_error=None, chunk=None,
                 project="app", credential="writer", token=_TOKEN):
        super().__init__(
            host="127.0.0.1",
            port=7443,
            server_name="localhost",
            project=project,
            credential=credential,
            token=token,
            ca_file="unused",
            timeout=3,
        )
        self._handler = handler
        self._connect_error = connect_error
        self._chunk = chunk
        self.connect_calls = []
        self.streams = []

    def _connect(self, context, deadline, session=False):
        self.connect_calls.append(session)
        if self._connect_error is not None:
            raise self._connect_error
        stream = _StubStream(self._handler, session=session, chunk=self._chunk)
        self.streams.append(stream)
        return stream


class KvPutManyOfflineTest(unittest.TestCase):
    def setUp(self):
        # Client construction and open_session each create a context.
        # These in-memory transports never perform a TLS handshake.
        contexts = patch("emda_db._tls_context")
        contexts.start()
        self.addCleanup(contexts.stop)

    def test_unsharded_only_absent_from_sharded_and_partitioned(self):
        self.assertTrue(hasattr(Client, "kv_put_many"))
        self.assertTrue(hasattr(Session, "kv_put_many"))
        self.assertFalse(hasattr(ShardedKv, "kv_put_many"))
        self.assertFalse(hasattr(PartitionedProject, "kv_put_many"))

        c1 = _StubClient(lambda *_: _frame_json({"ok": True, "result": None}), project="p1")
        c2 = _StubClient(lambda *_: _frame_json({"ok": True, "result": None}), project="p2")
        sharded = ShardedKv("layout-1", [c1, c2])
        partitioned = PartitionedProject([c1, c2])
        self.assertFalse(hasattr(sharded, "kv_put_many"))
        self.assertFalse(hasattr(partitioned, "kv_put_many"))

        with self.assertRaises(TypeError):
            c1.kv_put_many([("a", b"1")], kv_layout="layout-1")
        self.assertEqual(c1.connect_calls, [])

    def test_wire_format_order_hex_and_session_reuse(self):
        envelopes = []

        def handle(envelope, _session):
            envelopes.append(envelope)
            return _frame_json({"ok": True, "result": None})

        client = _StubClient(handle, chunk=7, project='p/"🐈', credential="op\\\n")
        entries = [
            ("z/key", bytes(range(256))),
            ('a/\x00"\\', bytearray(b"\x00\xab\xcd\xff")),
            ("e\u0301", b""),
            ("\u00e9", b"nfc"),
            ("é" * 511 + "x", b"\x0f"),
        ]
        self.assertIsNone(client.kv_put_many(entries))
        self.assertEqual(len(envelopes), 1)
        self.assertNotIn("kv_layout", envelopes[0])
        expected_op = {
            "op": "kv_put_many",
            "entries": [
                {"key": "z/key", "value_hex": bytes(range(256)).hex()},
                {"key": 'a/\x00"\\', "value_hex": "00abcdff"},
                {"key": "e\u0301", "value_hex": ""},
                {"key": "\u00e9", "value_hex": b"nfc".hex()},
                {"key": "é" * 511 + "x", "value_hex": "0f"},
            ],
        }
        expected_envelope = {
            "version": PROTOCOL_VERSION,
            "project": 'p/"🐈',
            "credential": "op\\\n",
            "token": _TOKEN,
            "operation": expected_op,
        }
        self.assertEqual(envelopes[0], expected_envelope)
        self.assertEqual(client.streams[0].sent_frames[0], _frame_json(expected_envelope))
        for item in envelopes[0]["operation"]["entries"]:
            self.assertEqual(item["value_hex"], item["value_hex"].lower())

        # Verify Session reuse with tuple-of-lists and 64 max-byte unique keys.
        prefix = "K\x00" + "é" * 509 + "z"
        max_entries = tuple([f"{prefix}{i:02d}", bytes([i])] for i in range(64))
        self.assertTrue(all(len(k.encode("utf-8")) == 1023 for k, _ in max_entries))
        with client.open_session() as session:
            self.assertIsNone(session.kv_put_many(max_entries))
            self.assertIsNone(session.kv_put_many((("solo", b""),)))
            self.assertFalse(client.streams[-1].closed)
        self.assertEqual(len(envelopes), 3)
        self.assertEqual(len(envelopes[1]["operation"]["entries"]), 64)
        self.assertEqual(envelopes[2]["operation"], {"op": "kv_put_many", "entries": [{"key": "solo", "value_hex": ""}]})

    def test_input_validation_before_send_keeps_session_open(self):
        class MisreportedList(list):
            def __len__(self):
                return 1

        class EndlessTuple(tuple):
            def __iter__(self):
                for i in range(65):
                    yield (f"k{i}", b"")
                raise AssertionError("read past the 65th entry")

        class EndlessPair(tuple):
            def __iter__(self):
                for item in ("k", b"v", b"extra"):
                    yield item
                raise AssertionError("read past the 3rd pair item")

        seen = []
        client = _StubClient(lambda env, _: (seen.append(env), _frame_json({"ok": True, "result": None}))[1])

        type_errors = [
            None,
            "ab",
            b"ab",
            123,
            {"a": b"1"},
            {("a", b"1")},
            (("a", b"1") for _ in range(1)),
            [{"key": "a", "value": b"1"}],
            ["ab"],
            [b"ab"],
            [None],
            [{"a", b"1"}],
            [(b"bytes-key", b"1")],
            [(None, b"1")],
            [(123, b"1")],
            [("k", "str-val")],
            [("k", None)],
            [("k", memoryview(b"1"))],
            [("k", [1, 2])],
            [("k", 123)],
        ]
        value_errors = [
            [],
            (),
            [(f"k{i}", b"") for i in range(65)],
            MisreportedList(),
            MisreportedList([(f"k{i}", b"") for i in range(65)]),
            EndlessTuple((("k0", b""),)),
            [()],
            [("k",)],
            [("k", b"1", b"2")],
            [EndlessPair(("k", b"v"))],
            [("", b"1")],
            [("a" * 1024, b"1")],
            [("é" * 512, b"1")],
            [("\ud800", b"1")],
            [("dup", b"1"), ("dup", b"2")],
            [("a", b"1"), ("b", b"2"), ("a", b"3")],
            [("çığ", b"1"), ("çığ", b"2")],
        ]

        for bad in type_errors:
            with self.subTest(client_type_error=bad), self.assertRaises(TypeError):
                client.kv_put_many(bad)
        for bad in value_errors:
            with self.subTest(client_value_error=bad), self.assertRaises(ValueError):
                client.kv_put_many(bad)
        self.assertEqual(client.connect_calls, [])
        self.assertEqual(seen, [])

        with client.open_session() as session:
            for bad in type_errors:
                with self.subTest(session_type_error=bad), self.assertRaises(TypeError):
                    session.kv_put_many(bad)
            for bad in value_errors:
                with self.subTest(session_value_error=bad), self.assertRaises(ValueError):
                    session.kv_put_many(bad)
            self.assertEqual(seen, [])
            self.assertFalse(client.streams[0].closed)
            self.assertIsNone(session.kv_put_many([("after", b"\x01\x02")]))
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["operation"], {"op": "kv_put_many", "entries": [{"key": "after", "value_hex": "0102"}]})

    def test_subclass_spoofing_cannot_bypass_validation_or_hex(self):
        class SpoofKey(str):
            def encode(self, *args, **kwargs):
                return b"short"

            def __hash__(self):
                return 0

            def __eq__(self, other):
                return False

        class SpoofBytes(bytes):
            def __len__(self):
                return 1

            def hex(self, *args, **kwargs):
                return "UPPER"

            def __buffer__(self, flags):
                return memoryview(b"spoofed")

        seen = []
        client = _StubClient(lambda env, _: (seen.append(env), _frame_json({"ok": True, "result": None}))[1])
        with self.assertRaises(ValueError):
            client.kv_put_many([(SpoofKey("a" * 1024), b"x")])
        with self.assertRaises(ValueError):
            client.kv_put_many([(SpoofKey("dup"), b"1"), (SpoofKey("dup"), b"2")])
        with self.assertRaises(ValueError):
            client.kv_put_many([("big", SpoofBytes(bytes(MAX_FRAME_BYTES // 2 + 1)))])
        self.assertEqual(seen, [])

        self.assertIsNone(client.kv_put_many([(SpoofKey("ok"), SpoofBytes(b"\xab\xcd"))]))
        self.assertEqual(seen[0]["operation"], {"op": "kv_put_many", "entries": [{"key": "ok", "value_hex": "abcd"}]})

        client.kv_put_many([("big", SpoofBytes(b"a" * 512)), ("empty", b"")])
        self.assertEqual(seen[1]["operation"]["entries"], [
            {"key": "big", "value_hex": "61" * 512}, {"key": "empty", "value_hex": ""}
        ])

    def test_batch_frames_match_json_across_size_threshold_and_escaping(self):
        client = _StubClient(lambda *_: _frame_json({"ok": True, "result": None}),
                             project='🐈"\\', credential="ç\twriter")
        keys = ['a"\\\n\x00', '🐈/\u2028', '","value_hex":"fa"}]', "é"]
        with client.open_session() as session:
            for size in (255, 256, 257, 511, 512, 513, 4096):
                rows = [(k, bytearray([i]) * size) for i, k in enumerate(keys)]
                rows[0] = (keys[0], b"")
                rows[1] = (keys[1], (bytes(range(256)) * 32)[:2 * size])
                expected = {"version": PROTOCOL_VERSION, "project": client._project,
                            "credential": client._credential, "token": _TOKEN,
                            "operation": {"op": "kv_put_many", "entries": [
                                {"key": k, "value_hex": v.hex()} for k, v in rows]}}
                session.kv_put_many(rows)
                self.assertEqual(client.streams[0].sent_frames[-1], _frame_json(expected))
                client.kv_put_many(rows)
                self.assertEqual(client.streams[-1].sent_frames[-1], _frame_json(expected))

    def test_last_large_entry_preserves_the_entire_small_prefix(self):
        client = _StubClient(lambda *_: _frame_json({"ok": True, "result": None}))
        rows = [(f"k{i}", bytearray([i]) * 511) for i in range(63)]
        rows.append(("last", bytes(range(256)) * 2))
        client.kv_put_many(rows)
        expected = [{"key": k, "value_hex": v.hex()} for k, v in rows]
        frame = _parse_frame(client.streams[0].sent_frames[0])
        self.assertEqual(frame["operation"]["entries"], expected)

    def test_mutable_input_is_copied_before_validating_next_entry(self):
        first = bytearray(b"a" * 2048)

        class Second(list):
            def __iter__(self):
                first.clear()
                return super().__iter__()

        client = _StubClient(lambda *_: _frame_json({"ok": True, "result": None}))
        client.kv_put_many([("first", first), Second(["second", b""])])
        self.assertEqual(first, b"")
        wire = _parse_frame(client.streams[0].sent_frames[0])
        self.assertEqual(wire["operation"]["entries"][0]["value_hex"], "61" * 2048)

    def test_large_batch_preserves_encoding_error_and_sends_nothing(self):
        client = _StubClient(lambda *_: self.fail("unexpected send"), project="invalid\ud800")
        value = b"a" * 2048
        op = {"op": "kv_put_many", "entries": [{"key": "k", "value_hex": value.hex()}]}
        with self.assertRaises(UnicodeEncodeError) as raw:
            client.request(op)
        with self.assertRaises(UnicodeEncodeError) as grouped:
            client.kv_put_many([("k", value)])
        self.assertEqual(grouped.exception.args, raw.exception.args)
        self.assertEqual(client.connect_calls, [])

    def test_raw_batch_never_splices_arbitrary_text(self):
        client = _StubClient(lambda *_: _frame_json({"ok": True, "result": None}))
        op = {"op": "kv_put_many", "entries": [
            {"key": "a", "value_hex": "00" * 2048 + '"}],"other":"x'}]}
        client.request(op)
        self.assertEqual(_parse_frame(client.streams[0].sent_frames[0])["operation"], op)

    def test_full_frame_limit_boundary_and_early_cap(self):
        seen = []
        client = _StubClient(lambda env, _: (seen.append(env), _frame_json({"ok": True, "result": None}))[1])

        base_op = {
            "op": "kv_put_many",
            "entries": [{"key": "a", "value_hex": ""}, {"key": "b", "value_hex": ""}],
        }
        base_envelope = {
            "version": PROTOCOL_VERSION,
            "project": "app",
            "credential": "writer",
            "token": _TOKEN,
            "operation": base_op,
        }
        overhead = len(_frame_json(base_envelope)) - 4
        key_a = "a" + ("x" * (overhead % 2))
        overhead += overhead % 2
        remaining_hex = MAX_FRAME_BYTES - overhead
        self.assertEqual(remaining_hex % 2, 0)
        total_bytes = remaining_hex // 2
        first_len = total_bytes // 2
        second_len = total_bytes - first_len
        first_val = bytes([0x12]) * first_len
        second_val = bytes([0x34]) * second_len

        with client.open_session() as session:
            # One byte over the exact full frame limit fails before transmission.
            with self.assertRaisesRegex(ValueError, "frame limit"):
                session.kv_put_many([(key_a + "y", first_val), ("b", second_val)])
            # Two values each under MAX_FRAME_BYTES // 2 whose sum exceeds the frame limit.
            with self.assertRaisesRegex(ValueError, "frame limit"):
                session.kv_put_many([("a", bytes(65536)), ("b", bytes(65536))])
            # Total value bytes exceeding MAX_FRAME_BYTES // 2 rejected early before hex().
            with self.assertRaisesRegex(ValueError, "frame limit"):
                session.kv_put_many([("a", bytes(100000)), ("b", bytes(40000))])
            self.assertEqual(seen, [])
            self.assertFalse(client.streams[0].closed)

            # Exact MAX_FRAME_BYTES succeeds on the same session.
            self.assertIsNone(session.kv_put_many([(key_a, first_val), ("b", second_val)]))

        self.assertEqual(len(seen), 1)
        self.assertEqual(len(client.streams[0].sent_frames[0]), MAX_FRAME_BYTES + 4)

    def test_malformed_ack_retires_session_without_retry_or_fallback(self):
        malformed_replies = [
            _frame_json({"ok": True, "result": False}),
            _frame_json({"ok": True, "result": True}),
            _frame_json({"ok": True, "result": 0}),
            _frame_json({"ok": True, "result": ""}),
            _frame_json({"ok": True, "result": []}),
            _frame_json({"ok": True, "result": {}}),
            _frame_json({"ok": True}),
            _frame_raw(b'{"ok":true,"result":null}')[:-1],
            _frame_raw(b'{"ok":true,"result":null}{}'),
        ]
        entries = [("a", b"1"), ("b", b"2")]
        for reply in malformed_replies:
            with self.subTest(reply=reply):
                seen = []

                def handle(env, _):
                    seen.append(env["operation"]["op"])
                    return reply

                client = _StubClient(handle)
                with self.assertRaises(ResponseUnknownError):
                    client.kv_put_many(entries)
                self.assertEqual(seen, ["kv_put_many"])
                self.assertEqual(len(client.connect_calls), 1)

                with client.open_session() as session:
                    with self.assertRaises(ResponseUnknownError):
                        session.kv_put_many(entries)
                    self.assertTrue(client.streams[-1].closed)
                    with self.assertRaises(ConnectError):
                        session.kv_put_many(entries)
                self.assertEqual(seen, ["kv_put_many", "kv_put_many"])
                self.assertEqual(len(client.streams[-1].sent_frames), 1)

    def test_server_and_transport_errors_never_retry_or_fallback(self):
        entries = [("a", b"1"), ("b", b"2")]

        # Non-protocol ServerErrors keep Session open and do not retry/fallback.
        for code in ("forbidden", "limit", "busy", "read_only", "conflict", "wrong_shard"):
            with self.subTest(code=code):
                replies = [_frame_json({"ok": False, "error": code}), _frame_json({"ok": True, "result": None})]
                seen = []
                client = _StubClient(lambda env, _: (seen.append(env["operation"]["op"]), replies.pop(0))[1])
                with client.open_session() as session:
                    with self.assertRaises(ServerError) as ctx:
                        session.kv_put_many(entries)
                    self.assertEqual(ctx.exception.code, code)
                    self.assertFalse(client.streams[0].closed)
                    self.assertIsNone(session.kv_put_many(entries))
                self.assertEqual(seen, ["kv_put_many", "kv_put_many"])

        # Protocol refusals retire Session without retry.
        for code in ("invalid_request", "unsupported_version"):
            with self.subTest(protocol_refusal=code):
                seen = []
                client = _StubClient(
                    lambda env, _: (seen.append(env["operation"]["op"]), _frame_json({"ok": False, "error": code}))[1]
                )
                with client.open_session() as session:
                    with self.assertRaises(ServerError) as ctx:
                        session.kv_put_many(entries)
                    self.assertEqual(ctx.exception.code, code)
                    self.assertTrue(client.streams[0].closed)
                    with self.assertRaises(ConnectError):
                        session.kv_put_many(entries)
                self.assertEqual(seen, ["kv_put_many"])

        # ConnectError before send does not retry.
        down = _StubClient(lambda *_: b"", connect_error=ConnectError("refused"))
        with self.assertRaises(ConnectError):
            down.kv_put_many(entries)
        self.assertEqual(len(down.connect_calls), 1)

        # Transport error after send becomes ResponseUnknownError and retires Session.
        broken = _StubClient(lambda *_: OSError("reset"))
        with broken.open_session() as session:
            with self.assertRaises(ResponseUnknownError):
                session.kv_put_many(entries)
            self.assertTrue(broken.streams[0].closed)
            with self.assertRaises(ConnectError):
                session.kv_put_many(entries)
        self.assertEqual(len(broken.streams[0].sent_frames), 1)


if __name__ == "__main__":
    unittest.main()
