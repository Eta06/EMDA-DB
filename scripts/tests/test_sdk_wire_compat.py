"""Offline protocol v1 regression test. No server, Git history or TLS keys required.

The v0.7 fixture contains request bodies captured from both v0.7.0 SDKs, in wire
order. Replies follow that revision's src/bin/emda_server/protocol.rs, where
parse_request maps an unknown operation to Failure::InvalidRequest.
The additive v0.8 fixture checks parsed requests, replies and error codes.
The post-v0.9 RC fixture covers kv_get_many, project_wake and atomic kv_put_many.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "sdk/python"))
import emda_db as sdk

FIXTURE = Path(__file__).with_name("fixtures") / "sdk_wire_v07.json"
FIXTURE_V08 = FIXTURE.with_name("sdk_wire_v08.json")
FIXTURE_RC = FIXTURE.with_name("sdk_wire_rc.json")
NODE = os.environ.get("NODE") or shutil.which("node")
KEY = "old/🐈"
VALUE = b"\x00\xff"
BATCH_KEYS = [KEY, "missing", "empty", KEY]
WAKE_RESULT = {"storage": "open"}


def frame(payload):
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    return len(body).to_bytes(4, "big") + body


def replay_stream(replies):
    stream = MagicMock()
    stream.__enter__.return_value = stream
    stream.__exit__.return_value = False
    stream.recv_into.side_effect = io.BytesIO(b"".join(map(frame, replies))).readinto
    return stream


def replay(client, replies):
    stream = Mock()
    stream.recv_into.side_effect = io.BytesIO(b"".join(map(frame, replies))).readinto
    return sdk.Session(client, stream), stream


def legacy_calls(s):
    s.kv_put(KEY, VALUE)
    value = s.kv_get(KEY)
    s.kv_keys("old/")
    s.kv_delete(KEY)
    s.kv_put(KEY, VALUE, kv_layout="layout-1")
    s.document_create("items", {"fields": []})
    s.document_insert("items", "1", {"label": "before"})
    s.document_replace("items", "1", {"label": "after"})
    s.document_get("items", "1")
    s.document_delete("items", "1")
    s.sql_read("SELECT label FROM items WHERE id = ?", [1])
    wake = s.project_wake()
    return value, wake


# Replace the transport before importing the SDK. Calling openSession uses the
# actual private Client encoder, unlike constructing a Session with a test codec.
NODE_TRANSPORT = r"""
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { syncBuiltinESMExports } from 'node:module';
import { readFileSync } from 'node:fs';
import tls from 'node:tls';

const { exchanges, rejection, rejections } = JSON.parse(readFileSync(0, 'utf8'));
const sent = [];
const replies = exchanges.map(x => x.reply);
class Socket extends EventEmitter {
  alpnProtocol = 'emda-session-v1';
  setNoDelay() {}
  destroy() {}
  write(frame) {
    assert.equal(frame.readUInt32BE(), frame.length - 4);
    sent.push(frame.subarray(4).toString('utf8'));
    const body = Buffer.from(JSON.stringify(replies.shift()));
    const prefix = Buffer.alloc(4);
    prefix.writeUInt32BE(body.length);
    queueMicrotask(() => this.emit('data', Buffer.concat([prefix, body])));
  }
}
tls.createSecureContext = () => ({});
tls.connect = () => {
  const socket = new Socket();
  queueMicrotask(() => socket.emit('secureConnect'));
  return socket;
};
syncBuiltinESMExports();
const { Client, ServerError, ConnectError } = await import(process.argv[1]);
const client = new Client({host: '127.0.0.1', port: 7443, project: 'app',
  credential: 'operator', token: 'ab'.repeat(32), ca: 'unused'});
const key = 'old/🐈', value = Buffer.from([0, 255]);
"""

NODE_REPLAY = NODE_TRANSPORT + r"""
const s = await client.openSession();
await s.kvPut(key, value);
assert.deepEqual(await s.kvGet(key), value);
await s.kvKeys('old/');
await s.kvDelete(key);
await s.kvPut(key, value, 'layout-1');
await s.documentCreate('items', {fields: []});
await s.documentInsert('items', '1', {label: 'before'});
await s.documentReplace('items', '1', {label: 'after'});
await s.documentGet('items', '1');
await s.documentDelete('items', '1');
await s.sqlRead('SELECT label FROM items WHERE id = ?', [1]);
assert.deepEqual(await s.projectWake(), {storage: 'open'});
s.close();
assert.deepEqual(sent, exchanges.map(x => JSON.stringify(x.request)));
for (const run of [s => s.kvComparePut(key, null, value), s => s.kvComparePut(key, value, value),
                   s => s.kvCompareDelete(key, value), s => s.kvGetMany([key, 'missing']),
                   s => s.kvPutMany([[key, value]])]) {
  const session = await client.openSession();
  replies.push(rejection);
  await assert.rejects(run(session), e => e instanceof ServerError && e.code === 'invalid_request');
  await assert.rejects(session.kvGet(key), ConnectError);
}
console.log(JSON.stringify(sent.slice(exchanges.length).map(x => JSON.parse(x))));
"""


NODE_REPLAY_V08 = NODE_TRANSPORT + r"""
const s = await client.openSession();
const replacement = Buffer.from([1, 254]);
const results = [
  await s.kvComparePut(key, null, value),
  await s.kvComparePut(key, value, replacement),
  await s.kvCompareDelete(key, replacement),
  await s.sql('INSERT INTO items (id, label, active, score, note) VALUES (?, ?, ?, ?, ?)',
              [1, 'after', true, -1.25, null]),
  await s.sql('CREATE TABLE items (id INTEGER PRIMARY KEY, label TEXT)'),
  await s.request({op: 'project_ping'}),
  await s.projectStatus(),
  await s.projectUsage(),
  await s.request({op: 'economy_reclaim', grant_bytes: 1048576}),
];
s.close();
// Node write methods validate the null ACK and resolve without a value.
assert.deepEqual(exchanges.slice(0, 3).map(x => x.reply.result), [null, null, null]);
assert.deepEqual(results.slice(0, 3), [undefined, undefined, undefined]);
assert.deepEqual(results.slice(3), exchanges.slice(3).map(x => x.reply.result));
for (const reply of rejections) {
  const session = await client.openSession();
  replies.push(reply);
  await assert.rejects(session.kvComparePut(key, null, value),
                       e => e instanceof ServerError && e.code === reply.error);
  if (reply.error === 'invalid_request') await assert.rejects(session.kvGet(key), ConnectError);
  session.close();
}
console.log(JSON.stringify(sent.map(x => JSON.parse(x))));
"""


NODE_REPLAY_RC = NODE_TRANSPORT + r"""
const batchKeys = [key, 'missing', 'empty', key];
const expectedBatch = [value, null, Buffer.alloc(0), value];
const wakeReply = exchanges[2].reply;
const singleReply = exchanges[1].reply;

const s = await client.openSession();
const results = [
  await s.kvGetMany(batchKeys),
  await s.kvGetMany(['missing']),
  await s.projectWake(),
  await s.kvPutMany([[key, value], ['empty', Buffer.alloc(0)]]),
];
s.close();
assert.deepEqual(results, [expectedBatch, [null], {storage: 'open'}, null]);
assert.deepEqual(sent, exchanges.map(x => JSON.stringify(x.request)));

// Verify one-shot Client calls match the same frozen wire contract.
replies.push(exchanges[0].reply, wakeReply);
assert.deepEqual(await client.kvGetMany(batchKeys), expectedBatch);
assert.deepEqual(await client.projectWake(), {storage: 'open'});

for (const reply of rejections) {
  const session = await client.openSession();
  replies.push(reply);
  const retiring = reply.error === 'invalid_request' || reply.error === 'unsupported_version';
  if (!retiring) replies.push(wakeReply);
  await assert.rejects(session.kvGetMany(batchKeys),
                       e => e instanceof ServerError && e.code === reply.error);
  if (retiring) {
    await assert.rejects(session.kvGet(key), ConnectError);
  } else {
    assert.deepEqual(await session.projectWake(), {storage: 'open'});
  }
  session.close();
}

for (const reply of [rejection, {error: 'forbidden', ok: false}]) {
  const session = await client.openSession();
  replies.push(reply);
  const retiring = reply.error === 'invalid_request' || reply.error === 'unsupported_version';
  if (!retiring) replies.push(singleReply);
  await assert.rejects(session.projectWake(),
                       e => e instanceof ServerError && e.code === reply.error);
  if (retiring) {
    await assert.rejects(session.kvGet(key), ConnectError);
  } else {
    assert.deepEqual(await session.kvGetMany(['missing']), [null]);
  }
  session.close();
}
console.log(JSON.stringify(sent));
"""


class WireCompatibility(unittest.TestCase):
    def setUp(self):
        self.fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.exchanges = self.fixture["exchanges"]
        base = self.exchanges[0]["request"]
        digest = hashlib.sha256(VALUE).hexdigest()
        self.post_v07 = [
            {**base, "operation": dict(op="kv_compare_put", key=KEY, expected_sha256="missing",
                                       value_hex=VALUE.hex())},
            {**base, "operation": dict(op="kv_compare_put", key=KEY, expected_sha256=digest,
                                       value_hex=VALUE.hex())},
            {**base, "operation": dict(op="kv_compare_delete", key=KEY, expected_sha256=digest)},
            {**base, "operation": dict(op="kv_get_many", keys=[KEY, "missing"])},
            {**base, "operation": dict(op="kv_put_many", entries=[dict(key=KEY, value_hex=VALUE.hex())])},
        ]

    def python_client(self):
        with patch.object(sdk, "_tls_context"):
            return sdk.Client(host="127.0.0.1", port=7443, server_name="localhost", project="app",
                                credential="operator", token="ab" * 32, ca_file="unused")

    def test_python(self):
        client = self.python_client()
        session, stream = replay(client, [x["reply"] for x in self.exchanges])
        with session:
            self.assertEqual(legacy_calls(session), (VALUE, WAKE_RESULT))
        self.assertEqual([call.args[0] for call in stream.sendall.call_args_list],
                         [frame(x["request"]) for x in self.exchanges])
        for expected, run in zip(self.post_v07, (lambda s: s.kv_compare_put(KEY, None, VALUE),
                                                 lambda s: s.kv_compare_put(KEY, VALUE, VALUE),
                                                 lambda s: s.kv_compare_delete(KEY, VALUE),
                                                 lambda s: s.kv_get_many([KEY, "missing"]),
                                                 lambda s: s.kv_put_many([(KEY, VALUE)])), strict=True):
            session, stream = replay(client, [self.fixture["rejection"]])
            with self.assertRaises(sdk.ServerError) as error:
                run(session)
            self.assertEqual(error.exception.code, "invalid_request")
            with self.assertRaises(sdk.ConnectError):
                session.kv_get(KEY)
            stream.sendall.assert_called_once()
            sent = stream.sendall.call_args.args[0]
            self.assertEqual(int.from_bytes(sent[:4], "big"), len(sent) - 4)
            self.assertEqual(json.loads(sent[4:]), expected)

    @unittest.skipUnless(NODE, "set NODE or install Node.js to test the Node SDK")
    def test_node(self):
        output = subprocess.check_output(
            [NODE, "--input-type=module", "-e", NODE_REPLAY, (ROOT / "sdk/node/index.js").as_uri()],
            input=FIXTURE.read_bytes(), timeout=15)
        self.assertEqual(json.loads(output), self.post_v07)

    def check_v08_requests(self, sent, fixture):
        expected = [x["request"] for x in fixture["exchanges"]]
        expected.extend([expected[0]] * len(fixture["rejections"]))
        for actual, request in zip(sent, expected, strict=True):
            # The server defaults omitted SQL params to the empty array.
            op = request["operation"]
            if op["op"] == "sql" and "params" not in op and actual["operation"].get("params") == []:
                request = {**request, "operation": {**op, "params": []}}
            # Compare JSON types too (Python considers True equal to 1).
            self.assertEqual(json.dumps(actual, sort_keys=True), json.dumps(request, sort_keys=True))

    def test_python_v08(self):
        fixture = json.loads(FIXTURE_V08.read_bytes())
        client = self.python_client()
        replies = [x["reply"] for x in fixture["exchanges"]]
        session, stream = replay(client, replies)
        replacement = bytes([1, 254])
        with session as s:
            results = [
                s.kv_compare_put(KEY, None, VALUE),
                s.kv_compare_put(KEY, VALUE, replacement),
                s.kv_compare_delete(KEY, replacement),
                s.sql("INSERT INTO items (id, label, active, score, note) VALUES (?, ?, ?, ?, ?)",
                      [1, "after", True, -1.25, None]),
                s.sql("CREATE TABLE items (id INTEGER PRIMARY KEY, label TEXT)"),
                s.request({"op": "project_ping"}),
                s.project_status(),
                s.project_usage(),
                s.request({"op": "economy_reclaim", "grant_bytes": 1048576}),
            ]
        self.assertEqual(results, [reply["result"] for reply in replies])
        frames = [call.args[0] for call in stream.sendall.call_args_list]
        for reply in fixture["rejections"]:
            session, stream = replay(client, [reply])
            with session, self.subTest(code=reply["error"]):
                with self.assertRaises(sdk.ServerError) as error:
                    session.kv_compare_put(KEY, None, VALUE)
                self.assertEqual(error.exception.code, reply["error"])
                if reply["error"] == "invalid_request":
                    with self.assertRaises(sdk.ConnectError):
                        session.kv_get(KEY)
                stream.sendall.assert_called_once()
                frames.append(stream.sendall.call_args.args[0])
        for data in frames:
            self.assertEqual(int.from_bytes(data[:4], "big"), len(data) - 4)
        self.check_v08_requests([json.loads(data[4:]) for data in frames], fixture)

    @unittest.skipUnless(NODE, "set NODE or install Node.js to test the Node SDK")
    def test_node_v08(self):
        fixture = FIXTURE_V08.read_bytes()
        output = subprocess.check_output(
            [NODE, "--input-type=module", "-e", NODE_REPLAY_V08, (ROOT / "sdk/node/index.js").as_uri()],
            input=fixture, timeout=15)
        self.check_v08_requests(json.loads(output), json.loads(fixture))

    def expected_rc_requests(self, fixture):
        exchanges = fixture["exchanges"]
        batch_req, single_req, wake_req, _ = [x["request"] for x in exchanges]
        expected = list(x["request"] for x in exchanges)
        expected.extend([batch_req, wake_req])  # one-shot Client calls
        for reply in fixture["rejections"]:
            expected.append(batch_req)
            if reply["error"] not in ("invalid_request", "unsupported_version"):
                expected.append(wake_req)
        expected.extend([wake_req, wake_req, single_req])
        return expected

    def test_python_rc(self):
        fixture = json.loads(FIXTURE_RC.read_bytes())
        client = self.python_client()
        exchanges = fixture["exchanges"]
        wake_reply = exchanges[2]["reply"]
        single_reply = exchanges[1]["reply"]

        session, stream = replay(client, [x["reply"] for x in exchanges])
        with session as s:
            results = [
                s.kv_get_many(BATCH_KEYS),
                s.kv_get_many(["missing"]),
                s.project_wake(),
                s.kv_put_many([(KEY, VALUE), ("empty", b"")]),
            ]
        self.assertEqual(results, [[VALUE, None, b"", VALUE], [None], WAKE_RESULT, None])
        frames = [call.args[0] for call in stream.sendall.call_args_list]
        self.assertEqual(frames, [frame(x["request"]) for x in exchanges])

        # Verify one-shot Client calls match the same frozen wire contract.
        batch_stream = replay_stream([exchanges[0]["reply"]])
        wake_stream = replay_stream([wake_reply])
        with patch.object(client, "_connect", side_effect=[batch_stream, wake_stream]):
            self.assertEqual(client.kv_get_many(BATCH_KEYS), [VALUE, None, b"", VALUE])
            self.assertEqual(client.project_wake(), WAKE_RESULT)
        batch_stream.sendall.assert_called_once()
        wake_stream.sendall.assert_called_once()
        frames.append(batch_stream.sendall.call_args.args[0])
        frames.append(wake_stream.sendall.call_args.args[0])

        for reply in fixture["rejections"]:
            retiring = reply["error"] in ("invalid_request", "unsupported_version")
            session, stream = replay(client, [reply] if retiring else [reply, wake_reply])
            with session, self.subTest(op="kv_get_many", code=reply["error"]):
                with self.assertRaises(sdk.ServerError) as error:
                    session.kv_get_many(BATCH_KEYS)
                self.assertEqual(error.exception.code, reply["error"])
                if retiring:
                    with self.assertRaises(sdk.ConnectError):
                        session.kv_get(KEY)
                    stream.sendall.assert_called_once()
                else:
                    self.assertEqual(session.project_wake(), WAKE_RESULT)
                frames.extend(call.args[0] for call in stream.sendall.call_args_list)

        for reply in (fixture["rejection"], {"error": "forbidden", "ok": False}):
            retiring = reply["error"] in ("invalid_request", "unsupported_version")
            session, stream = replay(client, [reply] if retiring else [reply, single_reply])
            with session, self.subTest(op="project_wake", code=reply["error"]):
                with self.assertRaises(sdk.ServerError) as error:
                    session.project_wake()
                self.assertEqual(error.exception.code, reply["error"])
                if retiring:
                    with self.assertRaises(sdk.ConnectError):
                        session.kv_get(KEY)
                    stream.sendall.assert_called_once()
                else:
                    self.assertEqual(session.kv_get_many(["missing"]), [None])
                frames.extend(call.args[0] for call in stream.sendall.call_args_list)

        self.assertEqual(frames, [frame(req) for req in self.expected_rc_requests(fixture)])

    @unittest.skipUnless(NODE, "set NODE or install Node.js to test the Node SDK")
    def test_node_rc(self):
        raw = FIXTURE_RC.read_bytes()
        fixture = json.loads(raw)
        output = subprocess.check_output(
            [NODE, "--input-type=module", "-e", NODE_REPLAY_RC, (ROOT / "sdk/node/index.js").as_uri()],
            input=raw, timeout=15)
        expected = [
            json.dumps(req, ensure_ascii=False, separators=(",", ":"))
            for req in self.expected_rc_requests(fixture)
        ]
        self.assertEqual(json.loads(output), expected)
