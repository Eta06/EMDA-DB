"""Offline unit tests for kv_keys on Client and Session using a stub transport."""

import json
import struct
import unittest
from unittest.mock import patch

from emda_db import (
    Client,
    ConnectError,
    PROTOCOL_VERSION,
    PartitionedProject,
    ResponseUnknownError,
    ServerError,
    Session,
    ShardedKv,
)

_TOKEN = "ab" * 32


def _frame_json(payload):
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return struct.pack("!I", len(body)) + body


def _frame_raw_json(text):
    body = text.encode("utf-8")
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

    def __init__(self, handler, *, session=False):
        self._handler = handler
        self._session = session
        self._incoming = bytearray()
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
        envelope = _parse_frame(bytes(data))
        reply = self._handler(envelope, self._session)
        if isinstance(reply, BaseException):
            raise reply
        self._incoming.extend(reply)

    def recv_into(self, view):
        if self.closed or not self._incoming:
            return 0
        count = min(len(view), len(self._incoming))
        view[:count] = self._incoming[:count]
        del self._incoming[:count]
        return count

    def close(self):
        self.closed = True


class _StubClient(Client):
    """Real Client subclass with _connect replaced by an in-memory stub."""

    def __init__(self, handler, *, connect_error=None):
        super().__init__(
            host="127.0.0.1",
            port=7443,
            server_name="localhost",
            project="app",
            credential="reader",
            token=_TOKEN,
            ca_file="unused",
            timeout=3,
        )
        self._handler = handler
        self._connect_error = connect_error
        self.connect_calls = []
        self.streams = []

    def _connect(self, context, deadline, session=False):
        self.connect_calls.append(session)
        if self._connect_error is not None:
            raise self._connect_error
        stream = _StubStream(self._handler, session=session)
        self.streams.append(stream)
        return stream


class _MemoryKvStore:
    """In-memory KV keyspace sorted in unsigned UTF-8 byte order."""

    def __init__(self, keys=(), *, max_page_keys=None):
        self.keys = set(keys)
        self.max_page_keys = max_page_keys
        self.requests = []

    def handle(self, envelope, session):
        self.requests.append((envelope, session))
        op = envelope["operation"]
        if op["op"] != "kv_keys":
            return _frame_json({"ok": False, "error": "invalid_operation"})
        prefix_bytes = op["prefix"].encode("utf-8")
        after_bytes = None if op["after"] is None else op["after"].encode("utf-8")
        limit = op["limit"]
        matching = sorted(
            (
                k for k in self.keys
                if k.encode("utf-8").startswith(prefix_bytes)
                and (after_bytes is None or k.encode("utf-8") > after_bytes)
            ),
            key=lambda k: k.encode("utf-8"),
        )
        cap = limit if self.max_page_keys is None else min(limit, self.max_page_keys)
        page = matching[:cap]
        next_after = page[-1] if len(matching) > len(page) and page else None
        return _frame_json({"ok": True, "result": {"keys": page, "next_after": next_after}})


class KvKeysOfflineTest(unittest.TestCase):
    def setUp(self):
        # Client construction and open_session each create a context.
        # These in-memory transports never perform a TLS handshake.
        contexts = patch("emda_db._tls_context")
        contexts.start()
        self.addCleanup(contexts.stop)

    def test_get_many_order_and_input_limits(self):
        seen = []

        def handle(envelope, _):
            op = envelope["operation"]
            seen.append(op)
            values = {"ç": "00ff", "empty": ""}
            return _frame_json({"ok": True, "result": [values.get(k) for k in op["keys"]]})

        client = _StubClient(handle)
        keys = ["ç", "missing", "empty", "ç"]
        self.assertEqual(client.kv_get_many(keys), [b"\x00\xff", None, b"", b"\x00\xff"])
        with client.open_session() as session:
            for invalid in ("k", [], ["k"] * 65, [""], [1], ["\ud800"], ["é" * 512]):
                with self.assertRaises((ValueError, TypeError)):
                    session.kv_get_many(invalid)
            self.assertEqual(seen, [{"op": "kv_get_many", "keys": keys}])
            self.assertEqual(session.kv_get_many(("é" * 511 + "x",) * 64), [None] * 64)
            self.assertEqual(len(seen), 2)

    def test_batch_validates_bounded_snapshot_before_transmission(self):
        class Misreported(list):
            def __len__(self):
                return 1

        class Endless(tuple):
            def __iter__(self):
                for _ in range(65):
                    yield "a"
                raise AssertionError("read past the first excess key")

        seen = []

        def handle(envelope, _):
            seen.append(envelope["operation"]["keys"])
            return _frame_json({"ok": True, "result": [None] * 3})

        client = _StubClient(handle)
        with client.open_session() as session:
            for keys in (Misreported(), Misreported(["a"] * 65), Endless(("a",)), ["a" * 1024]):
                with self.assertRaises(ValueError):
                    session.kv_get_many(keys)
            self.assertEqual(seen, [])
            valid = ["a" * 1023, "a\0b", "é" * 511 + "x"]
            self.assertEqual(session.kv_get_many(valid), [None] * 3)
            self.assertEqual(seen, [valid])

    def test_large_session_batch_and_generic_request_have_distinct_results(self):
        block = bytes(range(256)) * 254
        keys = ["k", "missing", "empty", "k"]
        result = [block.hex(), None, "", block.hex()]
        client = _StubClient(lambda *_: _frame_json({"ok": True, "result": result}))
        with client.open_session() as session:
            self.assertEqual(session.kv_get_many(keys), [block, None, b"", block])
            self.assertEqual(session.request({"op": "kv_get_many", "keys": keys}), result)

    def test_large_session_batch_json_fallback(self):
        block = "ff" * 16384
        for body in ('{"result":["' + block + '","00"],"ok":true}',
                     '{"ok":true,"result":["' + block + '","\\u00300"]}',
                     '{"ok":true,"result":["' + block + '", null]}'):
            client = _StubClient(lambda *_: _frame_raw_json(body))
            with client.open_session() as session:
                expected = None if "null" in body else bytes(1)
                self.assertEqual(session.kv_get_many(["a", "b"]), [bytes.fromhex(block), expected])

    def test_large_batch_requires_exact_count_delimiters_and_lowercase_hex(self):
        prefix = '{"ok":true,"result":["' + "ab" * 16384
        for tail in ('"]}', '","00","00"]}', '",null0]}', '","0"]}', '","aA"]}',
                     '","  "]}', '","00"]}x', '","00"]}{}', '","]}', '",,]}', '",0]}',
                     'AA","00"]}', '","00\\u0000"]}', '","é"]}'):
            with self.subTest(tail=tail):
                client = _StubClient(lambda *_: _frame_raw_json(prefix + tail))
                with client.open_session() as session:
                    with self.assertRaises(ResponseUnknownError):
                        session.kv_get_many(["a", "b"])
                    self.assertTrue(client.streams[0].closed)

    def test_get_many_retires_malformed_sessions(self):
        for bad in (None, "ff", [], [None], [None] * 3, [None, 1], ["", "FF"],
                    ["a", None], ["ff ", None], ["ff" * 130048, "00"]):
            client = _StubClient(lambda *_: _frame_json({"ok": True, "result": bad}))
            with client.open_session() as session:
                with self.assertRaises(ResponseUnknownError):
                    session.kv_get_many(["a", "b"])
                self.assertTrue(client.streams[0].closed)
                with self.assertRaises(ConnectError):
                    session.kv_get_many(["a"])

    def test_get_only_accepts_canonical_hex_and_retires_malformed_sessions(self):
        for value in (None, b"", b"\x00\xff", bytes(range(256)) * 511):
            frame = _frame_json({"ok": True, "result": value.hex() if value is not None else None})
            client = _StubClient(lambda *_: frame)
            with client.open_session() as session:
                self.assertEqual(session.kv_get("k"), value)
                self.assertFalse(client.streams[0].closed)
        for malformed in ("A0", "00 ff", "00\n", "  ", "1", "gg", "ＡＡ", 12, False, []):
            with self.subTest(malformed=malformed):
                frame = _frame_json({"ok": True, "result": malformed})
                client = _StubClient(lambda *_: frame)
                with client.open_session() as session:
                    with self.assertRaises(ResponseUnknownError):
                        session.kv_get("k")
                    self.assertTrue(client.streams[0].closed)
                    with self.assertRaises(ConnectError):
                        session.kv_get("k")
                self.assertEqual(len(client.connect_calls), 1)

    def test_write_results_are_strict_and_retire_sessions_without_retry(self):
        for method, args, malformed in (
            ("kv_put", ("k", b"v"), False),
            ("kv_delete", ("k",), True),
            ("kv_compare_put", ("k", None, b"v"), 0),
            ("kv_compare_delete", ("k", b"v"), {}),
            ("document_create", ("c", {}), []),
            ("document_insert", ("c", "id", {}), ""),
            ("document_replace", ("c", "id", {}), True),
            ("document_delete", ("c", "id"), None),
            ("document_delete", ("c", "id"), 1),
        ):
            with self.subTest(method=method, malformed=malformed):
                sends = []

                def handler(envelope, session):
                    sends.append((envelope["operation"]["op"], session))
                    return _frame_json({"ok": True, "result": malformed})

                client = _StubClient(handler)
                with self.assertRaises(ResponseUnknownError):
                    getattr(client, method)(*args)
                with client.open_session() as session:
                    with self.assertRaises(ResponseUnknownError):
                        getattr(session, method)(*args)
                    self.assertTrue(client.streams[-1].closed)
                    with self.assertRaises(ConnectError):
                        session.kv_put("next", b"v")
                self.assertEqual(sends, [(method, False), (method, True)])

    def test_write_refusal_and_document_delete_booleans_keep_session_open(self):
        replies = iter([{"ok": False, "error": "limit"},
                        {"ok": True, "result": True}, {"ok": True, "result": False}])
        client = _StubClient(lambda *_: _frame_json(next(replies)))
        with client.open_session() as session:
            with self.assertRaises(ServerError) as ctx:
                session.kv_put("k", b"v")
            self.assertEqual(ctx.exception.code, "limit")
            self.assertIs(session.document_delete("c", "id"), True)
            self.assertIs(session.document_delete("c", "id"), False)

    def test_protocol_refusal_closes_session_before_next_send(self):
        for code in ("invalid_request", "unsupported_version"):
            frame = _frame_json({"ok": False, "error": code})
            client = _StubClient(lambda *_: frame)
            with client.open_session() as session:
                with self.assertRaises(ServerError) as ctx:
                    session.kv_get("key")
                self.assertEqual(ctx.exception.code, code)
                self.assertTrue(client.streams[0].closed)
                with self.assertRaises(ConnectError):
                    session.kv_get("key")
            self.assertEqual(len(client.connect_calls), 1)

    def test_absent_from_sharded_and_partitioned_clients(self):
        self.assertFalse(hasattr(ShardedKv, "kv_keys"))
        self.assertFalse(hasattr(PartitionedProject, "kv_keys"))
        store = _MemoryKvStore()
        shards = [_StubClient(store.handle), _StubClient(store.handle)]
        sharded = ShardedKv("events-v1", shards)
        self.assertFalse(hasattr(sharded, "kv_keys"))

    def test_wire_format_defaults_and_session(self):
        store = _MemoryKvStore(["a/1", "a/2", "b/1"])
        client = _StubClient(store.handle)

        page = client.kv_keys()
        self.assertEqual(page, {"keys": ["a/1", "a/2", "b/1"], "next_after": None})
        self.assertEqual(len(store.requests), 1)
        envelope, is_session = store.requests[0]
        self.assertFalse(is_session)
        self.assertEqual(
            envelope,
            {
                "version": PROTOCOL_VERSION,
                "project": "app",
                "credential": "reader",
                "token": _TOKEN,
                "operation": {"op": "kv_keys", "prefix": "", "after": None, "limit": 64},
            },
        )
        self.assertNotIn("kv_layout", envelope)

        with client.open_session() as session:
            self.assertIsInstance(session, Session)
            p1 = session.kv_keys("a/", None, 1)
            p2 = session.kv_keys(prefix="a/", after=p1["next_after"], limit=1)
            self.assertEqual(p1, {"keys": ["a/1"], "next_after": "a/1"})
            self.assertEqual(p2, {"keys": ["a/2"], "next_after": None})

        self.assertEqual(len(store.requests), 3)
        self.assertTrue(store.requests[1][1])
        self.assertTrue(store.requests[2][1])
        self.assertEqual(
            store.requests[1][0]["operation"],
            {"op": "kv_keys", "prefix": "a/", "after": None, "limit": 1},
        )
        self.assertEqual(
            store.requests[2][0]["operation"],
            {"op": "kv_keys", "prefix": "a/", "after": "a/1", "limit": 1},
        )
        self.assertEqual(client.connect_calls, [False, True])

    def test_unsigned_utf8_ordering_and_live_keyspace_changes_between_pages(self):
        # Unsigned UTF-8 order:
        # "a" (0x61) < "z" (0x7a) < "é" (0xc3) < "€" (0xe2) < "\ue000" (0xee) < "😀" (0xf0)
        ordered = ["a", "z", "é", "€", "\ue000", "😀"]
        store = _MemoryKvStore(ordered)
        client = _StubClient(store.handle)

        # Full listing in one page verifies unsigned UTF-8 ordering across BMP and supplementary.
        all_keys = client.kv_keys(limit=128)
        self.assertEqual(all_keys, {"keys": ordered, "next_after": None})

        # Paginate across a mutating keyspace (no cross-page snapshot).
        first = client.kv_keys(limit=2)
        self.assertEqual(first, {"keys": ["a", "z"], "next_after": "z"})

        # Mutate between pages: insert before cursor ("b"), delete unseen ("é"), insert after cursor ("£" = 0xc2 0xa3).
        store.keys.add("b")
        store.keys.discard("é")
        store.keys.add("£")

        second = client.kv_keys(after=first["next_after"], limit=2)
        self.assertEqual(second, {"keys": ["£", "€"], "next_after": "€"})

        third = client.kv_keys(after=second["next_after"], limit=2)
        self.assertEqual(third, {"keys": ["\ue000", "😀"], "next_after": None})

    def test_short_page_with_next_after_and_boundary_lengths(self):
        # Server may return fewer than `limit` keys with next_after == keys[-1]
        # when truncating a page to stay within the 256 KiB response frame limit.
        store = _MemoryKvStore(["p/1", "p/2", "p/3"], max_page_keys=2)
        client = _StubClient(store.handle)

        p1 = client.kv_keys(prefix="p/", limit=64)
        self.assertEqual(p1, {"keys": ["p/1", "p/2"], "next_after": "p/2"})
        p2 = client.kv_keys(prefix="p/", after=p1["next_after"], limit=64)
        self.assertEqual(p2, {"keys": ["p/3"], "next_after": None})

        # Empty page and exclusive after == prefix boundary.
        empty_store = _MemoryKvStore(["p", "p/1", "p0"])
        empty_client = _StubClient(empty_store.handle)
        self.assertEqual(
            empty_client.kv_keys(prefix="p", after="p", limit=64),
            {"keys": ["p/1", "p0"], "next_after": None},
        )
        self.assertEqual(
            empty_client.kv_keys(prefix="missing/", limit=1),
            {"keys": [], "next_after": None},
        )

        # Exact 1023-byte UTF-8 boundaries for prefix, after, and returned keys.
        max_prefix = "é" * 511 + "a"  # 1023 UTF-8 bytes
        self.assertEqual(len(max_prefix.encode("utf-8")), 1023)
        max_key = "😀" + "x" * 1019  # 1023 UTF-8 bytes
        self.assertEqual(len(max_key.encode("utf-8")), 1023)
        boundary_store = _MemoryKvStore([max_prefix, max_key])
        boundary_client = _StubClient(boundary_store.handle)
        self.assertEqual(
            boundary_client.kv_keys(prefix=max_prefix, limit=1),
            {"keys": [max_prefix], "next_after": None},
        )
        self.assertEqual(
            boundary_client.kv_keys(prefix=max_prefix, after=max_prefix, limit=1),
            {"keys": [], "next_after": None},
        )
        self.assertEqual(
            boundary_client.kv_keys(prefix="😀", after="😀", limit=128),
            {"keys": [max_key], "next_after": None},
        )

    def test_input_validation_never_sends_requests_or_breaks_session(self):
        store = _MemoryKvStore(["a/1"])
        client = _StubClient(store.handle)

        invalid_calls = [
            # prefix validation
            ((None, None, 64), TypeError),
            ((123, None, 64), TypeError),
            ((b"a/", None, 64), TypeError),
            (("\ud800", None, 64), ValueError),
            (("a" * 1024, None, 64), ValueError),
            (("é" * 512, None, 64), ValueError),
            # after validation
            (("", "", 64), ValueError),
            (("a/", "", 64), ValueError),
            (("a/", 123, 64), TypeError),
            (("a/", b"a/1", 64), TypeError),
            (("a/", True, 64), TypeError),
            (("a/", "a/\ud800", 64), ValueError),
            (("a/", "a/" + "x" * 1022, 64), ValueError),
            (("😀", "😀" + "x" * 1020, 64), ValueError),
            (("a/", "a", 64), ValueError),
            (("a/", "b/1", 64), ValueError),
            # limit validation
            (("", None, 0), ValueError),
            (("", None, -1), ValueError),
            (("", None, 129), ValueError),
            (("", None, True), ValueError),
            (("", None, False), ValueError),
            (("", None, 1.0), ValueError),
            (("", None, 1.5), ValueError),
            (("", None, "64"), ValueError),
            (("", None, None), ValueError),
        ]

        for args, exc_type in invalid_calls:
            with self.subTest(args=args):
                with self.assertRaises(exc_type):
                    client.kv_keys(*args)
        self.assertEqual(client.connect_calls, [])
        self.assertEqual(store.requests, [])

        with client.open_session() as session:
            for args, exc_type in invalid_calls:
                with self.subTest(session_args=args):
                    with self.assertRaises(exc_type):
                        session.kv_keys(*args)
            self.assertEqual(store.requests, [])
            # Session stays open and healthy after client-side validation failures.
            self.assertEqual(session.kv_keys("a/"), {"keys": ["a/1"], "next_after": None})
            self.assertEqual(len(store.requests), 1)

    def test_strict_response_validation_rejects_malformed_pages(self):
        cases = [
            # Non-object or wrong envelope shape
            ("null_result", ("", None, 2), _frame_json({"ok": True, "result": None})),
            ("list_result", ("", None, 2), _frame_json({"ok": True, "result": []})),
            ("missing_keys", ("", None, 2), _frame_json({"ok": True, "result": {"next_after": None}})),
            ("missing_next_after", ("", None, 2), _frame_json({"ok": True, "result": {"keys": []}})),
            ("extra_field", ("", None, 2), _frame_json({"ok": True, "result": {"keys": [], "next_after": None, "more": True}})),
            ("keys_not_list", ("", None, 2), _frame_json({"ok": True, "result": {"keys": "a", "next_after": None}})),
            # Limit and item validation
            ("exceeds_limit", ("", None, 2), _frame_json({"ok": True, "result": {"keys": ["a", "b", "c"], "next_after": None}})),
            ("non_string_key", ("", None, 2), _frame_json({"ok": True, "result": {"keys": ["a", 1], "next_after": None}})),
            ("null_key", ("", None, 2), _frame_json({"ok": True, "result": {"keys": [None], "next_after": None}})),
            ("empty_key", ("", None, 2), _frame_json({"ok": True, "result": {"keys": [""], "next_after": None}})),
            ("oversized_ascii_key", ("", None, 2), _frame_json({"ok": True, "result": {"keys": ["a" * 1024], "next_after": None}})),
            ("oversized_utf8_key", ("", None, 2), _frame_json({"ok": True, "result": {"keys": ["é" * 512], "next_after": None}})),
            ("lone_surrogate_key", ("", None, 2), _frame_raw_json('{"ok":true,"result":{"keys":["\\uD800"],"next_after":null}}')),
            # Prefix and exclusive cursor validation
            ("outside_prefix", ("a/", None, 2), _frame_json({"ok": True, "result": {"keys": ["a/1", "b/1"], "next_after": None}})),
            ("equals_after", ("a/", "a/1", 2), _frame_json({"ok": True, "result": {"keys": ["a/1", "a/2"], "next_after": None}})),
            ("before_after_ascii", ("a/", "a/2", 2), _frame_json({"ok": True, "result": {"keys": ["a/1"], "next_after": None}})),
            ("before_after_utf8", ("", "😀", 2), _frame_json({"ok": True, "result": {"keys": ["\ue000"], "next_after": None}})),
            # Unsigned UTF-8 strict ordering
            ("duplicate_key", ("", None, 3), _frame_json({"ok": True, "result": {"keys": ["a", "a"], "next_after": None}})),
            ("descending_ascii", ("", None, 3), _frame_json({"ok": True, "result": {"keys": ["b", "a"], "next_after": None}})),
            ("prefix_order_reversed", ("", None, 3), _frame_json({"ok": True, "result": {"keys": ["a/10", "a/1"], "next_after": None}})),
            ("signed_byte_trap", ("", None, 3), _frame_json({"ok": True, "result": {"keys": ["é", "z"], "next_after": None}})),
            ("utf16_vs_utf8_trap", ("", None, 3), _frame_json({"ok": True, "result": {"keys": ["😀", "\ue000"], "next_after": None}})),
            # next_after invariants
            ("next_after_int", ("", None, 2), _frame_json({"ok": True, "result": {"keys": ["a"], "next_after": 1}})),
            ("next_after_on_empty", ("", None, 2), _frame_json({"ok": True, "result": {"keys": [], "next_after": "a"}})),
            ("next_after_not_last", ("", None, 2), _frame_json({"ok": True, "result": {"keys": ["a", "b"], "next_after": "a"}})),
            ("next_after_unknown_key", ("", None, 2), _frame_json({"ok": True, "result": {"keys": ["a", "b"], "next_after": "c"}})),
            ("next_after_empty_str", ("", None, 2), _frame_json({"ok": True, "result": {"keys": ["a"], "next_after": ""}})),
        ]

        for name, args, raw_frame in cases:
            with self.subTest(case=name):
                calls = 0

                def handler(_envelope, _session, frame=raw_frame):
                    nonlocal calls
                    calls += 1
                    return frame

                client = _StubClient(handler)
                with self.assertRaises(ResponseUnknownError):
                    client.kv_keys(*args)
                self.assertEqual(calls, 1)

                # Same bad response on a Session must raise ResponseUnknownError and retire the session.
                session_calls = 0

                def session_handler(_envelope, _session, frame=raw_frame):
                    nonlocal session_calls
                    session_calls += 1
                    return frame

                s_client = _StubClient(session_handler)
                with s_client.open_session() as session:
                    with self.assertRaises(ResponseUnknownError):
                        session.kv_keys(*args)
                    self.assertEqual(session_calls, 1)
                    self.assertTrue(s_client.streams[0].closed)
                    with self.assertRaises(ConnectError):
                        session.kv_keys(*args)
                    self.assertEqual(session_calls, 1)

    def test_no_retries_on_connect_server_and_transport_errors(self):
        # ConnectError before send: never retries.
        failing_client = _StubClient(
            lambda _env, _sess: _frame_json({"ok": True, "result": {"keys": [], "next_after": None}}),
            connect_error=ConnectError("refused"),
        )
        with self.assertRaises(ConnectError):
            failing_client.kv_keys()
        self.assertEqual(failing_client.connect_calls, [False])

        # ServerError: never retries, preserves code, keeps session usable.
        responses = [
            _frame_json({"ok": False, "error": "forbidden"}),
            _frame_json({"ok": False, "error": "busy"}),
            _frame_json({"ok": True, "result": {"keys": ["a"], "next_after": None}}),
        ]
        seen = 0

        def server_error_handler(_envelope, _session):
            nonlocal seen
            reply = responses[seen]
            seen += 1
            return reply

        client = _StubClient(server_error_handler)
        with self.assertRaises(ServerError) as ctx:
            client.kv_keys("secret/")
        self.assertEqual(ctx.exception.code, "forbidden")
        self.assertEqual(seen, 1)

        with client.open_session() as session:
            with self.assertRaises(ServerError) as ctx:
                session.kv_keys()
            self.assertEqual(ctx.exception.code, "busy")
            self.assertEqual(seen, 2)
            self.assertEqual(session.kv_keys(), {"keys": ["a"], "next_after": None})
            self.assertEqual(seen, 3)

        # Truncated response: ResponseUnknownError, never retries, retires session.
        trunc_calls = 0

        def truncated_handler(_envelope, _session):
            nonlocal trunc_calls
            trunc_calls += 1
            return struct.pack("!I", 10) + b'{"ok":'

        trunc_client = _StubClient(truncated_handler)
        with self.assertRaises(ResponseUnknownError):
            trunc_client.kv_keys()
        self.assertEqual(trunc_calls, 1)

        with trunc_client.open_session() as session:
            with self.assertRaises(ResponseUnknownError):
                session.kv_keys()
            self.assertEqual(trunc_calls, 2)
            with self.assertRaises(ConnectError):
                session.kv_keys()
            self.assertEqual(trunc_calls, 2)


if __name__ == "__main__":
    unittest.main()
