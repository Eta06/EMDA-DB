"""Offline KV protocol parity regression tests across Python and Node SDKs.

Exercises the real SDK serializers and Session framing paths without a server,
TLS keys, or network. Compares canonical request envelopes (independent of JSON
property order), binary value round-trips across fast-path size boundaries
(63/64/65, 511/512/513, 64 KiB), valid JSON key escaping, and malformed reply
rejection with session retirement.
"""

import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "sdk/python"))
import emda_db as sdk

NODE = os.environ.get("NODE") or shutil.which("node")

AUTH = {
    "project": "app",
    "credential": "operator",
    "token": "ab" * 32,
}

# Valid UTF-8 keys covering JSON escapes, control bytes, non-ASCII/astral code
# points, JS line separators, and framing/array delimiter traps.
ESCAPED_KEYS = (
    'quote/"\\slash',
    "ctrl/\x00\x08\x0c\n\r\t\x1f",
    "unicode/çığİ/🐈/\u2028\u2029",
    'trap/","value_hex":"aa"}}[0]',
)

# Binary payload sizes straddling Rust's 128-hex (64-byte) response fast path,
# Python's 1024-hex (512-byte) PUT splice fast path / Rust's 512-byte hex
# decoder chunk boundary, and 64 KiB frames.
BOUNDARY_SIZES = (0, 63, 64, 65, 511, 512, 513, 65536)


def payload_bytes(size):
    return bytes((i * 37 + 13) % 256 for i in range(size))


def frame(body):
    return struct.pack("!I", len(body)) + body


def b64(raw):
    return base64.b64encode(raw).decode("ascii")


def parse_request_frame(raw):
    if len(raw) < 4:
        raise AssertionError("request frame shorter than 4-byte header")
    (declared,) = struct.unpack("!I", raw[:4])
    if declared != len(raw) - 4 or not 1 <= declared <= sdk.MAX_FRAME_BYTES:
        raise AssertionError(f"invalid request frame length: declared={declared}, actual={len(raw) - 4}")
    return json.loads(raw[4:].decode("utf-8"))


class _ChunkedStream:
    """In-memory framed stream delivering scripted replies in deterministic chunks."""

    def __init__(self, replies):
        self._replies = list(replies)
        self._incoming = bytearray()
        self._chunk = 4096
        self.sent = []
        self.closed = False

    def sendall(self, data):
        if self.closed:
            raise OSError("stream already closed")
        self.sent.append(parse_request_frame(bytes(data)))
        if not self._replies:
            raise AssertionError("unexpected extra request sent")
        reply = self._replies.pop(0)
        self._incoming = bytearray(base64.b64decode(reply["raw_b64"]))
        self._chunk = reply["chunk"]

    def recv_into(self, target):
        if self.closed or not self._incoming:
            return 0
        count = min(len(target), self._chunk, len(self._incoming))
        target[:count] = self._incoming[:count]
        del self._incoming[:count]
        return count

    def settimeout(self, _value):
        pass

    def close(self):
        self.closed = True


def _reply(raw, *, chunk=3, close_after=False):
    return {"raw_b64": b64(raw), "chunk": chunk, "close_after": close_after}


def _ack_reply(chunk=3):
    return _reply(frame(b'{"ok":true,"result":null}'), chunk=chunk)


def _build_plan():
    escaping = []
    small_hex = b"\x00\x0f\xf0\xff".hex()
    alt_hex = b"\x10\x20".hex()
    boundary_512_hex = payload_bytes(512).hex()

    for key in ESCAPED_KEYS:
        escaping.extend([
            (
                {"method": "kv_put", "key": key, "value_hex": small_hex, "kv_layout": None},
                _ack_reply(),
            ),
            (
                {"method": "kv_put", "key": key, "value_hex": boundary_512_hex, "kv_layout": None},
                _ack_reply(),
            ),
            (
                {"method": "kv_put", "key": key, "value_hex": boundary_512_hex, "kv_layout": "shard-1"},
                _ack_reply(),
            ),
            (
                {"method": "kv_get", "key": key, "kv_layout": None},
                _reply(frame(b'{"ok":true,"result":"' + small_hex.encode("ascii") + b'"}')),
            ),
            (
                {"method": "kv_get", "key": key, "kv_layout": "shard-1"},
                _reply(frame(b'{"ok":true,"result":null}')),
            ),
            (
                {"method": "kv_delete", "key": key, "kv_layout": None},
                _ack_reply(),
            ),
            (
                {"method": "kv_compare_put", "key": key, "expected_hex": None, "value_hex": small_hex},
                _ack_reply(),
            ),
            (
                {"method": "kv_compare_put", "key": key, "expected_hex": small_hex, "value_hex": alt_hex},
                _ack_reply(),
            ),
            (
                {"method": "kv_compare_delete", "key": key, "expected_hex": alt_hex},
                _ack_reply(),
            ),
        ])

    size_roundtrips = []
    for size in BOUNDARY_SIZES:
        value_hex = payload_bytes(size).hex()
        chunk = 4099 if size > 1024 else 3
        key = f"size/{size}"
        size_roundtrips.append((
            {"method": "kv_put", "key": key, "value_hex": value_hex, "kv_layout": None},
            _ack_reply(chunk=chunk),
        ))
        # Canonical Rust response_frame shape (hits Rust >=128-hex & Python alnum fast paths).
        size_roundtrips.append((
            {"method": "kv_get", "key": key, "kv_layout": None},
            _reply(frame(b'{"ok":true,"result":"' + value_hex.encode("ascii") + b'"}'), chunk=chunk),
        ))
        if size in (0, 64, 512, 65536):
            # Non-canonical JSON property order (falls back to JSON parser in Python).
            size_roundtrips.append((
                {"method": "kv_get", "key": f"{key}/reordered", "kv_layout": None},
                _reply(frame(b'{"result":"' + value_hex.encode("ascii") + b'","ok":true}'), chunk=chunk),
            ))
        if size in (511, 512, 513):
            size_roundtrips.append((
                {"method": "kv_put", "key": f"{key}/sharded", "value_hex": value_hex, "kv_layout": "layout-1"},
                _ack_reply(chunk=chunk),
            ))

    # Missing-key replies in both property orders and JSON-escaped hex digits.
    size_roundtrips.extend([
        (
            {"method": "kv_get", "key": "missing/canonical", "kv_layout": None},
            _reply(frame(b'{"ok":true,"result":null}'), chunk=3),
        ),
        (
            {"method": "kv_get", "key": "missing/reordered", "kv_layout": None},
            _reply(frame(b'{"result":null,"ok":true}'), chunk=3),
        ),
        (
            {"method": "kv_get", "key": "escaped/hex", "kv_layout": None},
            _reply(frame(br'{"ok":true,"result":"00\u0030\u0030"}'), chunk=3),
        ),
    ])

    get_step = {"method": "kv_get", "key": "bad/key", "kv_layout": None}
    put_512_step = {"method": "kv_put", "key": "bad/put", "value_hex": boundary_512_hex, "kv_layout": None}
    delete_step = {"method": "kv_delete", "key": "bad/del", "kv_layout": None}

    malformed_replies = [
        # Frame header and truncation failures.
        {"name": "zero_length_header", "step": get_step,
         "reply": _reply(b"\x00\x00\x00\x00", chunk=2)},
        {"name": "oversized_length_header", "step": get_step,
         "reply": _reply(struct.pack("!I", sdk.MAX_FRAME_BYTES + 1) + b"{}", chunk=3)},
        {"name": "empty_eof", "step": get_step,
         "reply": _reply(b"", chunk=3, close_after=True)},
        {"name": "truncated_header", "step": get_step,
         "reply": _reply(b"\x00\x00", chunk=1, close_after=True)},
        {"name": "truncated_body_on_put", "step": put_512_step,
         "reply": _reply(struct.pack("!I", 25) + b'{"ok":true', chunk=4, close_after=True)},
        # Fast-path boundary, UTF-8, and JSON syntax traps.
        {"name": "overlapping_string_prefix_suffix", "step": get_step,
         "reply": _reply(frame(b'{"ok":true,"result":"}'), chunk=3)},
        {"name": "trailing_garbage_inside_frame", "step": put_512_step,
         "reply": _reply(frame(b'{"ok":true,"result":null}{}'), chunk=7)},
        {"name": "concatenated_string_envelopes", "step": get_step,
         "reply": _reply(frame(b'{"ok":true,"result":"aa"}{"ok":true,"result":"bb"}'), chunk=7)},
        {"name": "invalid_utf8_in_body", "step": get_step,
         "reply": _reply(frame(b'{"ok":true,"result":"\xff\xfe"}'), chunk=5)},
        {"name": "truncated_json_in_body", "step": get_step,
         "reply": _reply(frame(b'{"ok":true,"result":'), chunk=5)},
        # Envelope shape and error-code validation.
        {"name": "array_envelope", "step": get_step,
         "reply": _reply(frame(b"[]"), chunk=3)},
        {"name": "null_envelope", "step": get_step,
         "reply": _reply(frame(b"null"), chunk=3)},
        {"name": "missing_result_field", "step": delete_step,
         "reply": _reply(frame(b'{"ok":true}'), chunk=3)},
        {"name": "numeric_ok_true", "step": put_512_step,
         "reply": _reply(frame(b'{"ok":1,"result":null}'), chunk=5)},
        {"name": "numeric_ok_false", "step": get_step,
         "reply": _reply(frame(b'{"ok":0,"error":"busy"}'), chunk=5)},
        {"name": "uppercase_error_code", "step": get_step,
         "reply": _reply(frame(b'{"ok":false,"error":"BUSY"}'), chunk=5)},
        {"name": "empty_error_code", "step": get_step,
         "reply": _reply(frame(b'{"ok":false,"error":""}'), chunk=5)},
        {"name": "overlong_error_code", "step": get_step,
         "reply": _reply(frame(b'{"ok":false,"error":"' + b"a" * 49 + b'"}'), chunk=7)},
        {"name": "newline_in_error_code", "step": get_step,
         "reply": _reply(frame(br'{"ok":false,"error":"busy\n"}'), chunk=7)},
        {"name": "missing_error_field", "step": get_step,
         "reply": _reply(frame(b'{"ok":false}'), chunk=3)},
        # Non-canonical hex on kv_get (short, >=64B, >=512B, 64 KiB fast-path lengths).
        {"name": "hex_uppercase_short", "step": get_step,
         "reply": _reply(frame(b'{"ok":true,"result":"AA"}'), chunk=3)},
        {"name": "hex_uppercase_65b", "step": get_step,
         "reply": _reply(frame(b'{"ok":true,"result":"' + b"ab" * 64 + b'CD"}'), chunk=19)},
        {"name": "hex_odd_short", "step": get_step,
         "reply": _reply(frame(b'{"ok":true,"result":"a"}'), chunk=3)},
        {"name": "hex_odd_512b", "step": get_step,
         "reply": _reply(frame(b'{"ok":true,"result":"' + b"ab" * 512 + b'c"}'), chunk=127)},
        {"name": "hex_nonhex_64kib", "step": get_step,
         "reply": _reply(frame(b'{"ok":true,"result":"' + b"00" * 32767 + b'Z0"}'), chunk=4099)},
        {"name": "hex_embedded_space", "step": get_step,
         "reply": _reply(frame(b'{"ok":true,"result":"00 ff"}'), chunk=5)},
        {"name": "hex_leading_space", "step": get_step,
         "reply": _reply(frame(b'{"ok":true,"result":" 00"}'), chunk=5)},
        {"name": "hex_trailing_newline", "step": get_step,
         "reply": _reply(frame(br'{"ok":true,"result":"00\n"}'), chunk=5)},
        {"name": "hex_nonstring_int", "step": get_step,
         "reply": _reply(frame(b'{"ok":true,"result":0}'), chunk=5)},
        {"name": "hex_nonstring_bool", "step": get_step,
         "reply": _reply(frame(b'{"ok":true,"result":false}'), chunk=5)},
        {"name": "hex_nonstring_object", "step": get_step,
         "reply": _reply(frame(b'{"ok":true,"result":{}}'), chunk=5)},
        # Typed write acknowledgement rejection (including 512B fast-path PUT).
        {"name": "put_512_bool_ack", "step": put_512_step,
         "reply": _reply(frame(b'{"ok":true,"result":false}'), chunk=5)},
        {"name": "put_512_string_ack", "step": put_512_step,
         "reply": _reply(frame(b'{"ok":true,"result":"00"}'), chunk=5)},
        {"name": "put_512_int_ack", "step": put_512_step,
         "reply": _reply(frame(b'{"ok":true,"result":0}'), chunk=5)},
        {"name": "delete_bool_ack", "step": delete_step,
         "reply": _reply(frame(b'{"ok":true,"result":true}'), chunk=5)},
    ]

    # Rust server serializes Rejected as {"error":...,"ok":false}.
    server_errors = [
        {
            "name": "busy_keeps_session",
            "first": get_step,
            "followup": get_step,
            "expect_closed": False,
            "replies": [
                _reply(frame(b'{"error":"busy","ok":false}'), chunk=5),
                _reply(frame(b'{"ok":true,"result":"00ff"}'), chunk=5),
            ],
        },
        {
            "name": "invalid_request_retires_session",
            "first": get_step,
            "followup": get_step,
            "expect_closed": True,
            "replies": [_reply(frame(b'{"error":"invalid_request","ok":false}'), chunk=5)],
        },
        {
            "name": "unsupported_version_retires_session",
            "first": get_step,
            "followup": get_step,
            "expect_closed": True,
            "replies": [_reply(frame(b'{"error":"unsupported_version","ok":false}'), chunk=5)],
        },
    ]

    return {
        "auth": AUTH,
        "escaping": [{"step": step, "reply": reply} for step, reply in escaping],
        "size_roundtrips": [{"step": step, "reply": reply} for step, reply in size_roundtrips],
        "malformed_replies": malformed_replies,
        "server_errors": server_errors,
    }


def _expected_envelope(step):
    method = step["method"]
    if method == "kv_put":
        op = {"op": "kv_put", "key": step["key"], "value_hex": step["value_hex"]}
    elif method == "kv_get":
        op = {"op": "kv_get", "key": step["key"]}
    elif method == "kv_delete":
        op = {"op": "kv_delete", "key": step["key"]}
    elif method == "kv_compare_put":
        expected = (
            "missing"
            if step["expected_hex"] is None
            else hashlib.sha256(bytes.fromhex(step["expected_hex"])).hexdigest()
        )
        op = {
            "op": "kv_compare_put",
            "key": step["key"],
            "expected_sha256": expected,
            "value_hex": step["value_hex"],
        }
    elif method == "kv_compare_delete":
        expected = hashlib.sha256(bytes.fromhex(step["expected_hex"])).hexdigest()
        op = {
            "op": "kv_compare_delete",
            "key": step["key"],
            "expected_sha256": expected,
        }
    else:
        raise AssertionError(f"unknown method: {method}")
    envelope = {
        "version": sdk.PROTOCOL_VERSION,
        "project": AUTH["project"],
        "credential": AUTH["credential"],
        "token": AUTH["token"],
        "operation": op,
    }
    if step.get("kv_layout") is not None:
        envelope["kv_layout"] = step["kv_layout"]
    return envelope


def _run_python_op(session, step):
    method = step["method"]
    layout = step.get("kv_layout")
    if method == "kv_put":
        result = session.kv_put(step["key"], bytes.fromhex(step["value_hex"]), kv_layout=layout)
        assert result is None
        return None
    if method == "kv_get":
        result = session.kv_get(step["key"], kv_layout=layout)
        if result is None:
            return None
        assert isinstance(result, bytes)
        return result.hex()
    if method == "kv_delete":
        result = session.kv_delete(step["key"], kv_layout=layout)
        assert result is None
        return None
    if method == "kv_compare_put":
        expected = None if step["expected_hex"] is None else bytes.fromhex(step["expected_hex"])
        result = session.kv_compare_put(step["key"], expected, bytes.fromhex(step["value_hex"]))
        assert result is None
        return None
    if method == "kv_compare_delete":
        result = session.kv_compare_delete(step["key"], bytes.fromhex(step["expected_hex"]))
        assert result is None
        return None
    raise AssertionError(f"unknown method: {method}")


def _run_python_plan(plan):
    with patch.object(sdk, "_tls_context"):
        client = sdk.Client(
            host="127.0.0.1",
            port=7443,
            server_name="localhost",
            project=plan["auth"]["project"],
            credential=plan["auth"]["credential"],
            token=plan["auth"]["token"],
            ca_file="unused",
        )

    def run_sequence(items):
        stream = _ChunkedStream([item["reply"] for item in items])
        results = []
        with sdk.Session(client, stream) as session:
            for item in items:
                results.append(_run_python_op(session, item["step"]))
            closed_before_exit = stream.closed
        return {"sent": stream.sent, "results": results, "closed_during_session": closed_before_exit}

    escaping = run_sequence(plan["escaping"])
    size_roundtrips = run_sequence(plan["size_roundtrips"])

    malformed = []
    for item in plan["malformed_replies"]:
        stream = _ChunkedStream([item["reply"]])
        with sdk.Session(client, stream) as session:
            rejected = False
            try:
                _run_python_op(session, item["step"])
            except sdk.ResponseUnknownError:
                rejected = True
            closed = stream.closed
            followup_connect_error = False
            try:
                session.kv_get("after-malformed")
            except sdk.ConnectError:
                followup_connect_error = True
        malformed.append({
            "name": item["name"],
            "rejected": rejected,
            "closed": closed,
            "followup_connect_error": followup_connect_error,
            "sent_count": len(stream.sent),
            "sent": stream.sent,
        })

    server_errors = []
    for item in plan["server_errors"]:
        stream = _ChunkedStream(item["replies"])
        with sdk.Session(client, stream) as session:
            code = None
            try:
                _run_python_op(session, item["first"])
            except sdk.ServerError as error:
                code = error.code
            closed_after_first = stream.closed
            if item["expect_closed"]:
                followup = None
                try:
                    _run_python_op(session, item["followup"])
                except sdk.ConnectError:
                    followup = "connect_error"
            else:
                followup = _run_python_op(session, item["followup"])
        server_errors.append({
            "name": item["name"],
            "code": code,
            "closed_after_first": closed_after_first,
            "followup": followup,
            "sent_count": len(stream.sent),
        })

    return {
        "escaping": escaping,
        "size_roundtrips": size_roundtrips,
        "malformed_replies": malformed,
        "server_errors": server_errors,
    }


# Replace node:tls before importing the Node SDK so openSession exercises the
# real private Client.#encodeRequest and Session framing/decoding paths.
NODE_HARNESS = r"""
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { readFileSync } from 'node:fs';
import { syncBuiltinESMExports } from 'node:module';
import tls from 'node:tls';

const plan = JSON.parse(readFileSync(0, 'utf8'));
const decodeUtf8 = new TextDecoder('utf-8', { fatal: true });
const pendingReplies = [];
let activeSocket = null;

class StubSocket extends EventEmitter {
  alpnProtocol = 'emda-session-v1';
  destroyed = false;
  sent = [];

  constructor(replies) {
    super();
    this.replies = replies;
  }

  setNoDelay() {}

  destroy() {
    this.destroyed = true;
  }

  write(frame) {
    assert.equal(this.destroyed, false, 'write on destroyed socket');
    const copy = Buffer.from(frame);
    assert.ok(copy.length >= 4, 'frame shorter than 4-byte header');
    const declared = copy.readUInt32BE(0);
    assert.equal(declared, copy.length - 4, 'frame header length mismatch');
    assert.ok(declared >= 1 && declared <= MAX_FRAME_BYTES, 'frame size out of bounds');
    this.sent.push(JSON.parse(decodeUtf8.decode(copy.subarray(4))));
    const reply = this.replies.shift();
    assert.ok(reply !== undefined, 'unexpected extra request');
    const raw = Buffer.from(reply.raw_b64, 'base64');
    const chunk = reply.chunk;
    queueMicrotask(() => {
      if (this.destroyed) return;
      if (raw.length > 0) {
        if (chunk && raw.length > chunk) {
          for (let offset = 0; offset < raw.length; offset += chunk) {
            if (this.destroyed) return;
            this.emit('data', raw.subarray(offset, offset + chunk));
          }
        } else {
          this.emit('data', raw);
        }
      }
      if (!this.destroyed && reply.close_after) {
        this.emit('close');
      }
    });
  }
}

tls.createSecureContext = () => ({});
tls.connect = () => {
  const socket = new StubSocket(pendingReplies.shift());
  activeSocket = socket;
  queueMicrotask(() => socket.emit('secureConnect'));
  return socket;
};
syncBuiltinESMExports();

const {
  Client,
  ConnectError,
  MAX_FRAME_BYTES,
  ResponseUnknownError,
  ServerError,
} = await import(process.argv[1]);

const client = new Client({
  host: '127.0.0.1',
  port: 7443,
  serverName: 'localhost',
  project: plan.auth.project,
  credential: plan.auth.credential,
  token: plan.auth.token,
  ca: 'unused',
});

async function openStub(replies) {
  pendingReplies.push([...replies]);
  const session = await client.openSession();
  return { session, socket: activeSocket };
}

async function runOp(session, step) {
  const layout = step.kv_layout ?? undefined;
  switch (step.method) {
    case 'kv_put':
      assert.equal(await session.kvPut(step.key, Buffer.from(step.value_hex, 'hex'), layout), null);
      return null;
    case 'kv_get': {
      const value = await session.kvGet(step.key, layout);
      if (value === null) return null;
      assert.ok(value instanceof Uint8Array, 'kvGet did not return bytes');
      return Buffer.from(value).toString('hex');
    }
    case 'kv_delete':
      assert.equal(await session.kvDelete(step.key, layout), null);
      return null;
    case 'kv_compare_put':
      assert.equal(
        await session.kvComparePut(
          step.key,
          step.expected_hex === null ? null : Buffer.from(step.expected_hex, 'hex'),
          Buffer.from(step.value_hex, 'hex'),
        ),
        undefined,
      );
      return null;
    case 'kv_compare_delete':
      assert.equal(
        await session.kvCompareDelete(step.key, Buffer.from(step.expected_hex, 'hex')),
        undefined,
      );
      return null;
    default:
      throw new Error(`unknown method: ${step.method}`);
  }
}

async function runSequence(items) {
  const { session, socket } = await openStub(items.map((item) => item.reply));
  const results = [];
  let closedDuringSession = false;
  try {
    for (const item of items) {
      results.push(await runOp(session, item.step));
    }
    closedDuringSession = socket.destroyed;
  } finally {
    session.close();
  }
  return { sent: socket.sent, results, closed_during_session: closedDuringSession };
}

const escaping = await runSequence(plan.escaping);
const sizeRoundtrips = await runSequence(plan.size_roundtrips);

const malformed = [];
for (const item of plan.malformed_replies) {
  const { session, socket } = await openStub([item.reply]);
  let rejected = false;
  try {
    await runOp(session, item.step);
  } catch (err) {
    if (err instanceof ResponseUnknownError) rejected = true;
    else throw err;
  }
  const closed = socket.destroyed;
  let followupConnectError = false;
  try {
    await session.kvGet('after-malformed');
  } catch (err) {
    if (err instanceof ConnectError) followupConnectError = true;
    else throw err;
  }
  session.close();
  malformed.push({
    name: item.name,
    rejected,
    closed,
    followup_connect_error: followupConnectError,
    sent_count: socket.sent.length,
    sent: socket.sent,
  });
}

const serverErrors = [];
for (const item of plan.server_errors) {
  const { session, socket } = await openStub(item.replies);
  let code = null;
  try {
    await runOp(session, item.first);
  } catch (err) {
    if (err instanceof ServerError) code = err.code;
    else throw err;
  }
  const closedAfterFirst = socket.destroyed;
  let followup = null;
  if (item.expect_closed) {
    try {
      await runOp(session, item.followup);
    } catch (err) {
      if (err instanceof ConnectError) followup = 'connect_error';
      else throw err;
    }
  } else {
    followup = await runOp(session, item.followup);
  }
  session.close();
  serverErrors.push({
    name: item.name,
    code,
    closed_after_first: closedAfterFirst,
    followup,
    sent_count: socket.sent.length,
  });
}

process.stdout.write(JSON.stringify({
  escaping,
  size_roundtrips: sizeRoundtrips,
  malformed_replies: malformed,
  server_errors: serverErrors,
}));
"""


def _run_node_plan(plan):
    output = subprocess.check_output(
        [NODE, "--input-type=module", "-e", NODE_HARNESS, (ROOT / "sdk/node/index.js").as_uri()],
        input=json.dumps(plan, ensure_ascii=False).encode("utf-8"),
        timeout=30,
    )
    return json.loads(output.decode("utf-8"))


class SdkFrameParityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan = _build_plan()
        cls.python_outcome = _run_python_plan(cls.plan)

    def _assert_canonical_outcome(self, outcome):
        # Escaped keys: every emitted envelope matches canonical protocol JSON.
        self.assertFalse(outcome["escaping"]["closed_during_session"])
        self.assertEqual(
            outcome["escaping"]["sent"],
            [_expected_envelope(item["step"]) for item in self.plan["escaping"]],
        )
        small_hex = b"\x00\x0f\xf0\xff".hex()
        expected_escaping_results = []
        for item in self.plan["escaping"]:
            step = item["step"]
            if step["method"] == "kv_get" and step["kv_layout"] is None:
                expected_escaping_results.append(small_hex)
            else:
                expected_escaping_results.append(None)
        self.assertEqual(outcome["escaping"]["results"], expected_escaping_results)

        # Boundary binary sizes (0, 63/64/65, 511/512/513, 64 KiB) + property order fallback.
        self.assertFalse(outcome["size_roundtrips"]["closed_during_session"])
        self.assertEqual(
            outcome["size_roundtrips"]["sent"],
            [_expected_envelope(item["step"]) for item in self.plan["size_roundtrips"]],
        )
        expected_size_results = []
        for item in self.plan["size_roundtrips"]:
            step = item["step"]
            if step["method"] == "kv_put":
                expected_size_results.append(None)
            elif step["key"].startswith("missing/"):
                expected_size_results.append(None)
            elif step["key"] == "escaped/hex":
                expected_size_results.append("0000")
            else:
                size = int(step["key"].split("/")[1])
                expected_size_results.append(payload_bytes(size).hex())
        self.assertEqual(outcome["size_roundtrips"]["results"], expected_size_results)

        # Malformed replies: every case rejects with ResponseUnknownError, retires
        # the session, refuses further sends with ConnectError, and never retries.
        for item, record in zip(self.plan["malformed_replies"], outcome["malformed_replies"]):
            with self.subTest(malformed=item["name"]):
                self.assertEqual(record["name"], item["name"])
                self.assertTrue(record["rejected"])
                self.assertTrue(record["closed"])
                self.assertTrue(record["followup_connect_error"])
                self.assertEqual(record["sent_count"], 1)
                self.assertEqual(record["sent"], [_expected_envelope(item["step"])])

        # ServerError handling with Rust's {"error":...,"ok":false} property order.
        expected_errors = [
            {
                "name": "busy_keeps_session",
                "code": "busy",
                "closed_after_first": False,
                "followup": "00ff",
                "sent_count": 2,
            },
            {
                "name": "invalid_request_retires_session",
                "code": "invalid_request",
                "closed_after_first": True,
                "followup": "connect_error",
                "sent_count": 1,
            },
            {
                "name": "unsupported_version_retires_session",
                "code": "unsupported_version",
                "closed_after_first": True,
                "followup": "connect_error",
                "sent_count": 1,
            },
        ]
        self.assertEqual(outcome["server_errors"], expected_errors)

    def test_python_canonical_kv_frames_and_rejections(self):
        self._assert_canonical_outcome(self.python_outcome)

    @unittest.skipUnless(NODE, "set NODE or install Node.js to test the Node SDK")
    def test_node_and_python_canonical_kv_frame_parity(self):
        node_outcome = _run_node_plan(self.plan)
        self._assert_canonical_outcome(node_outcome)
        self.assertEqual(node_outcome, self.python_outcome)


if __name__ == "__main__":
    unittest.main()
