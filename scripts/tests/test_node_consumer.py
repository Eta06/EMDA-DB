"""Offline Node.js SDK consumer tests for option names and argument types.

Closes the gap left by Function.length checks in test_sdk_api_contract.py, which
cannot inspect option-object keys, defaults after the first default parameter,
or runtime argument validation. Exercises the real sdk/node Client, Session,
ShardedKv, PartitionedProject, and documentPartitionIndex without a server,
network, Git history, or external crypto tools.
"""
import os
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]
SDK_URL = (ROOT / "sdk/node/index.js").as_uri()
NODE = os.environ.get("NODE") or shutil.which("node")

# Shared ESM harness: wraps real tls.createSecureContext and tls.checkServerIdentity
# so real OpenSSL PEM parsing runs while recording exact option bags, and stubs
# tls.connect with an in-memory framed socket for offline Client/Session tests.
HARNESS = r"""
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { EventEmitter } from 'node:events';
import { syncBuiltinESMExports } from 'node:module';
import tls from 'node:tls';

// Minimal valid ASN.1 DER X.509 CertificateList accepted by real OpenSSL addCRL.
const CRL_DER = Buffer.from(
  '303b3029300a06082a8648ce3d040302300c310a300806035504030c0174'
  + '170d3236303130313030303030305a300a06082a8648ce3d04030203020000',
  'hex',
);
const CRL_PEM = `-----BEGIN X509 CRL-----\n${CRL_DER.toString('base64')}\n-----END X509 CRL-----\n`;
const CA_PEM = tls.rootCertificates[0];
const TOKEN = 'aB'.repeat(32);

const origCreateSecureContext = tls.createSecureContext;
const ctxCalls = [];
const connectCalls = [];
const identityChecks = [];
let nextConnectMode = 'auto'; // 'auto' | 'manual'
let nextAlpn = 'emda-session-v1';
let scriptedReplies = [];
const sockets = [];
const sentEnvelopes = [];

function frameJson(payload) {
  const body = Buffer.from(JSON.stringify(payload));
  const header = Buffer.alloc(4);
  header.writeUInt32BE(body.length);
  return Buffer.concat([header, body]);
}

function frameRawJson(text) {
  const body = Buffer.from(text, 'utf8');
  const header = Buffer.alloc(4);
  header.writeUInt32BE(body.length);
  return Buffer.concat([header, body]);
}

class StubSocket extends EventEmitter {
  constructor(alpn) {
    super();
    this.alpnProtocol = alpn;
    this.destroyed = false;
    this.writes = [];
  }
  setNoDelay() {}
  destroy() { this.destroyed = true; }
  write(frame) {
    assert.equal(frame.readUInt32BE(0), frame.length - 4);
    const raw = frame.subarray(4).toString('utf8');
    const parsed = JSON.parse(raw);
    this.writes.push({ raw, parsed });
    sentEnvelopes.push({ raw, parsed });
    if (nextConnectMode === 'auto') {
      assert.ok(scriptedReplies.length > 0, `missing scripted reply for ${raw}`);
      const reply = scriptedReplies.shift();
      const bytes = typeof reply === 'string' ? frameRawJson(reply) : frameJson(reply);
      queueMicrotask(() => { if (!this.destroyed) this.emit('data', bytes); });
    }
  }
}

tls.createSecureContext = (opts) => {
  ctxCalls.push(opts);
  return origCreateSecureContext(opts);
};
tls.checkServerIdentity = (host, cert) => {
  identityChecks.push({ host, cert });
  return undefined;
};
tls.connect = (opts) => {
  connectCalls.push(opts);
  const socket = new StubSocket(opts.ALPNProtocols ? nextAlpn : false);
  sockets.push(socket);
  if (nextConnectMode === 'auto') {
    queueMicrotask(() => { if (!socket.destroyed) socket.emit('secureConnect'); });
  }
  return socket;
};
syncBuiltinESMExports();

const sdk = await import(process.argv[1]);
const {
  PROTOCOL_VERSION, MAX_FRAME_BYTES,
  Client, Session, ShardedKv, PartitionedProject,
  ConnectError, ResponseUnknownError, ServerError,
  documentPartitionIndex,
} = sdk;

const baseOptions = (overrides = {}) => ({
  host: 'db.example', port: 7443, project: 'app',
  credential: 'operator', token: TOKEN, ca: CA_PEM, ...overrides,
});

function resetRecorder() {
  ctxCalls.length = 0;
  connectCalls.length = 0;
  identityChecks.length = 0;
  scriptedReplies = [];
  sockets.length = 0;
  sentEnvelopes.length = 0;
  nextConnectMode = 'auto';
  nextAlpn = 'emda-session-v1';
}

function sendReply(socket, result, error) {
  socket.emit('secureConnect');
  socket.emit('data', frameJson(error ? { ok: false, error } : { ok: true, result }));
}

const tick = () => new Promise((resolve) => setImmediate(resolve));
"""


def run_node(script: str) -> None:
    proc = subprocess.run(
        [NODE, "--input-type=module", "-e", HARNESS + "\n" + script, SDK_URL],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"Node consumer check failed (exit {proc.returncode}):\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )


@unittest.skipUnless(NODE, "set NODE or install Node.js to test the Node SDK")
class NodeConsumerContract(unittest.TestCase):
    def test_v09_baseline_and_rc_exports_surface(self):
        run_node(r"""
        assert.equal(PROTOCOL_VERSION, 1);
        assert.equal(MAX_FRAME_BYTES, 256 * 1024);

        const ce = new ConnectError('down');
        assert.ok(ce instanceof Error && ce.name === 'ConnectError' && ce.message === 'down');
        const rue = new ResponseUnknownError('ambiguous');
        assert.ok(rue instanceof Error && rue.name === 'ResponseUnknownError');
        const se = new ServerError('conflict');
        assert.ok(se instanceof Error && se.name === 'ServerError' && se.code === 'conflict' && se.message === 'conflict');

        // Direct Session construction remains part of the exported v0.9 surface.
        const rawSocket = new StubSocket('emda-session-v1');
        scriptedReplies.push({ ok: true, result: { storage: 'open' } });
        const direct = new Session(rawSocket, 2000, (op, kvLayout) => frameJson({
          version: PROTOCOL_VERSION, project: 'app', credential: 'operator',
          token: TOKEN, operation: op, kv_layout: kvLayout,
        }));
        assert.deepEqual(await direct.projectStatus(), { storage: 'open' });
        direct.close();
        await assert.rejects(direct.projectStatus(), ConnectError);

        // openSession negotiates emda-session-v1 ALPN and rejects missing ALPN.
        const client = new Client(baseOptions());
        nextAlpn = false;
        await assert.rejects(client.openSession(), ConnectError);
        assert.deepEqual(connectCalls.at(-1).ALPNProtocols, ['emda-session-v1']);
        nextAlpn = 'emda-session-v1';
        """)

    def test_client_options_v09_baseline_and_server_crl(self):
        run_node(r"""
        // v0.9 baseline required options + defaults (serverName -> host, timeoutMs -> 3000, crl -> undefined).
        const cMin = new Client(baseOptions());
        assert.equal(ctxCalls.length, 1);
        assert.equal(ctxCalls[0].ca, CA_PEM);
        assert.equal(ctxCalls[0].crl, undefined);
        assert.equal(ctxCalls[0].minVersion, 'TLSv1.3');
        assert.equal(ctxCalls[0].maxVersion, 'TLSv1.3');
        assert.equal(ctxCalls[0].ecdhCurve, 'X25519MLKEM768');
        assert.equal(ctxCalls[0].ciphers, 'TLS_AES_256_GCM_SHA384');

        scriptedReplies.push({ ok: true, result: { storage: 'open' } });
        await cMin.projectStatus();
        assert.equal(connectCalls[0].host, 'db.example');
        assert.equal(connectCalls[0].port, 7443);
        assert.equal(connectCalls[0].servername, 'db.example');
        assert.equal(connectCalls[0].rejectUnauthorized, true);
        connectCalls[0].checkServerIdentity('other', { cn: 1 });
        assert.equal(identityChecks.at(-1).host, 'db.example');
        assert.deepEqual(sentEnvelopes[0].parsed, {
          version: 1, project: 'app', credential: 'operator',
          token: TOKEN, operation: { op: 'project_status' },
        });

        // Explicit v0.9 serverName (hostname vs IPv4/IPv6), port boundaries, ca Buffer/Array, timeoutMs bounds.
        for (const [host, serverName, expectedSni] of [
          ['127.0.0.1', 'tenant.example', 'tenant.example'],
          ['127.0.0.1', undefined, undefined],
          ['::1', '::1', undefined],
        ]) {
          resetRecorder();
          const c = new Client(baseOptions({ host, serverName, port: 1, ca: Buffer.from(CA_PEM), timeoutMs: 60_000 }));
          scriptedReplies.push({ ok: true, result: { storage: 'open' } });
          await c.projectStatus();
          assert.equal(connectCalls[0].port, 1);
          assert.equal(connectCalls[0].servername, expectedSni);
          connectCalls[0].checkServerIdentity('ignored', {});
          assert.equal(identityChecks.at(-1).host, serverName ?? host);
        }
        assert.ok(new Client(baseOptions({ port: 65535, ca: [CA_PEM], timeoutMs: 1 })));

        // Verify timeoutMs option name actually controls request and session deadlines (not ignored).
        resetRecorder();
        const origNow = performance.now.bind(performance);
        let now = 100;
        performance.now = () => now;
        try {
          nextConnectMode = 'manual';
          const fast = new Client(baseOptions({ timeoutMs: 50 }));
          const pending = fast.projectStatus();
          now = 150;
          sockets[0].emit('secureConnect');
          await assert.rejects(pending, ConnectError);
          assert.equal(sentEnvelopes.length, 0);

          const opening = fast.openSession();
          now = 200;
          sockets[1].emit('secureConnect');
          await assert.rejects(opening, ConnectError);
        } finally {
          performance.now = origNow;
          nextConnectMode = 'auto';
        }

        // Post-v0.9 addition: serverCrl option (string, Buffer, mixed array, defensive copy).
        resetRecorder();
        new Client(baseOptions({ serverCrl: CRL_PEM }));
        assert.deepEqual(ctxCalls.at(-1).crl, [CRL_PEM]);

        const crlBuf = Buffer.from(CRL_PEM);
        new Client(baseOptions({ serverCrl: crlBuf }));
        assert.deepEqual(ctxCalls.at(-1).crl, [crlBuf]);

        const crlList = [CRL_PEM, crlBuf];
        new Client(baseOptions({ serverCrl: crlList }));
        const captured = ctxCalls.at(-1).crl;
        crlList.push('mutated');
        assert.deepEqual(captured, [CRL_PEM, crlBuf]);

        // v0.9 Client option rejections (TypeError).
        for (const bad of [
          undefined, null,
          baseOptions({ host: undefined }),
          baseOptions({ host: '' }),
          baseOptions({ host: 123 }),
          baseOptions({ serverName: '' }),
          baseOptions({ serverName: null }),
          baseOptions({ serverName: 42 }),
          baseOptions({ port: 0 }),
          baseOptions({ port: -1 }),
          baseOptions({ port: 65536 }),
          baseOptions({ port: 7443.5 }),
          baseOptions({ port: '7443' }),
          baseOptions({ port: Number.NaN }),
          baseOptions({ timeoutMs: 0 }),
          baseOptions({ timeoutMs: -1 }),
          baseOptions({ timeoutMs: 60_001 }),
          baseOptions({ timeoutMs: 1.5 }),
          baseOptions({ timeoutMs: '3000' }),
          baseOptions({ timeoutMs: null }),
          baseOptions({ project: 1 }),
          baseOptions({ project: null }),
          baseOptions({ credential: undefined }),
          baseOptions({ credential: 99 }),
          baseOptions({ token: 'a'.repeat(63) }),
          baseOptions({ token: 'a'.repeat(65) }),
          baseOptions({ token: 'g'.repeat(64) }),
          baseOptions({ token: Buffer.alloc(32) }),
          baseOptions({ ca: '' }),
          baseOptions({ ca: null }),
          baseOptions({ ca: undefined }),
          baseOptions({ ca: false }),
        ]) {
          assert.throws(() => new Client(bad), TypeError);
        }

        // Post-v0.9 serverCrl rejections: invalid types/empties + malformed PEM via real OpenSSL.
        for (const serverCrl of [
          undefined, null, false, 0, '', Buffer.alloc(0),
          new Uint8Array([65]), [], Array(1), [''], [Buffer.alloc(0)],
          [new Uint8Array([65])], [{}],
        ]) {
          assert.throws(() => new Client(baseOptions({ serverCrl })), TypeError);
        }
        assert.throws(() => new Client(baseOptions({ serverCrl: 'not-a-pem-crl' })));
        """)

    def test_client_and_session_optional_args_and_argument_types(self):
        run_node(r"""
        const client = new Client(baseOptions());
        const session = await client.openSession();
        const targets = [
          ['Client', client],
          ['Session', session],
        ];
        const longUtf8 = 'é'.repeat(511) + 'a'; // 1023 UTF-8 bytes
        const tooLongUtf8 = 'é'.repeat(512);    // 1024 UTF-8 bytes
        const digest = (b) => createHash('sha256').update(b).digest('hex');

        for (const [label, target] of targets) {
          sentEnvelopes.length = 0;

          // --- v0.9 kvKeys(prefix = '', after = null, limit = 64) ---
          for (const [args, expectedOp] of [
            [[], { op: 'kv_keys', prefix: '', after: null, limit: 64 }],
            [[undefined, undefined, undefined], { op: 'kv_keys', prefix: '', after: null, limit: 64 }],
            [['u/'], { op: 'kv_keys', prefix: 'u/', after: null, limit: 64 }],
            [['u/', 'u/1'], { op: 'kv_keys', prefix: 'u/', after: 'u/1', limit: 64 }],
            [['u/', 'u/1', 1], { op: 'kv_keys', prefix: 'u/', after: 'u/1', limit: 1 }],
            [[longUtf8, null, 128], { op: 'kv_keys', prefix: longUtf8, after: null, limit: 128 }],
          ]) {
            scriptedReplies.push({ ok: true, result: { keys: [], next_after: null } });
            assert.deepEqual(await target.kvKeys(...args), { keys: [], next_after: null }, label);
            assert.deepEqual(sentEnvelopes.at(-1).parsed.operation, expectedOp, label);
          }
          const beforeBadKeys = sentEnvelopes.length;
          for (const bad of [
            [null], [123], [Buffer.from('a')], ['\uD800'],
            ['a', 123], ['a', false], ['a', Buffer.from('a')], ['a', '\uD800'],
          ]) {
            await assert.rejects(target.kvKeys(...bad), TypeError, `${label} kvKeys ${bad}`);
          }
          for (const bad of [
            [tooLongUtf8], ['a'.repeat(1024)],
            ['', ''], ['a/', 'b/1'], ['', tooLongUtf8],
            ['', null, 0], ['', null, -1], ['', null, 129], ['', null, 1.5],
            ['', null, '64'], ['', null, null], ['', null, Number.NaN], ['', null, true], ['', null, 1n],
          ]) {
            await assert.rejects(target.kvKeys(...bad), RangeError, `${label} kvKeys ${bad}`);
          }
          assert.equal(sentEnvelopes.length, beforeBadKeys, `${label} bad kvKeys must not send`);

          // --- v0.9 optional kvLayout on kvGet, kvPut, kvDelete, request ---
          const view = new Uint8Array([9, 0xde, 0xad, 9]).subarray(1, 3);
          scriptedReplies.push(
            { ok: true, result: 'dead' },
            { ok: true, result: null },
            { ok: true, result: null },
            { ok: true, result: null },
            { ok: true, result: null },
            { ok: true, result: { ok: 1 } },
          );
          assert.deepEqual(await target.kvGet('k'), Buffer.from([0xde, 0xad]));
          assert.equal(Object.hasOwn(sentEnvelopes.at(-1).parsed, 'kv_layout'), false);
          assert.equal(await target.kvGet('k', 'a'.repeat(48)), null);
          assert.equal(sentEnvelopes.at(-1).parsed.kv_layout, 'a'.repeat(48));
          assert.equal(await target.kvPut('k', view, 'shard-01'), null);
          assert.equal(sentEnvelopes.at(-1).parsed.kv_layout, 'shard-01');
          assert.equal(sentEnvelopes.at(-1).parsed.operation.value_hex, 'dead');
          assert.equal(await target.kvPut('k', new Uint8Array(0)), null);
          assert.equal(sentEnvelopes.at(-1).parsed.operation.value_hex, '');
          assert.equal(await target.kvDelete('k', 'a'), null);
          assert.equal(sentEnvelopes.at(-1).parsed.kv_layout, 'a');
          assert.deepEqual(await target.request({ op: 'project_ping' }, 'layout-1'), { ok: 1 });
          assert.equal(sentEnvelopes.at(-1).parsed.kv_layout, 'layout-1');

          const beforeBadKv = sentEnvelopes.length;
          for (const badLayout of ['', 'a'.repeat(49), 'Upper', 'under_score', 'a/b', null, 123, {}]) {
            await assert.rejects(target.kvGet('k', badLayout), TypeError);
            await assert.rejects(target.kvPut('k', view, badLayout), TypeError);
            await assert.rejects(target.kvDelete('k', badLayout), TypeError);
            await assert.rejects(target.request({ op: 'project_ping' }, badLayout), TypeError);
          }
          for (const badVal of ['abc', null, undefined, new ArrayBuffer(2), [1, 2], {}]) {
            assert.throws(() => target.kvPut('k', badVal), TypeError);
          }
          assert.throws(() => target.kvPut('k', new Uint8Array(MAX_FRAME_BYTES / 2 + 1)), RangeError);
          assert.equal(sentEnvelopes.length, beforeBadKv);

          // --- v0.9 kvComparePut / kvCompareDelete argument types ---
          const prev = Buffer.from([1, 2]);
          scriptedReplies.push({ ok: true, result: null }, { ok: true, result: null }, { ok: true, result: null });
          assert.equal(await target.kvComparePut('c', null, view), undefined);
          assert.equal(sentEnvelopes.at(-1).parsed.operation.expected_sha256, 'missing');
          assert.equal(await target.kvComparePut('c', prev, new Uint8Array(0)), undefined);
          assert.equal(sentEnvelopes.at(-1).parsed.operation.expected_sha256, digest(prev));
          assert.equal(await target.kvCompareDelete('c', view), undefined);
          assert.equal(sentEnvelopes.at(-1).parsed.operation.expected_sha256, digest(view));

          const beforeBadCmp = sentEnvelopes.length;
          for (const badVal of [null, undefined, 'x', [1]]) {
            await assert.rejects(target.kvComparePut('c', null, badVal), TypeError);
          }
          await assert.rejects(target.kvComparePut('c', null, new Uint8Array(MAX_FRAME_BYTES / 2 + 1)), RangeError);
          for (const badExp of [undefined, 'hex', 123, {}]) {
            await assert.rejects(target.kvComparePut('c', badExp, view), TypeError);
            await assert.rejects(target.kvCompareDelete('c', badExp), TypeError);
          }
          await assert.rejects(target.kvCompareDelete('c', null), TypeError);
          assert.equal(sentEnvelopes.length, beforeBadCmp);

          scriptedReplies.push({ ok: true, result: null });
          assert.equal(await target.kvPutMany([['a', Buffer.alloc(0)], [longUtf8, new Uint8Array([0, 255])]]), null);
          assert.deepEqual(sentEnvelopes.at(-1).parsed.operation, {
            op: 'kv_put_many', entries: [{ key: 'a', value_hex: '' }, { key: longUtf8, value_hex: '00ff' }],
          });
          const beforeBadPut = sentEnvelopes.length;
          await assert.rejects(target.kvPutMany([['a', view], ['a', view]]), RangeError);
          await assert.rejects(target.kvPutMany([['a', '00ff']]), TypeError);
          assert.equal(sentEnvelopes.length, beforeBadPut);

          // --- Post-v0.9 kvGetMany(keys) ---
          const inputKeys = ['a', longUtf8, 'a'];
          scriptedReplies.push({ ok: true, result: ['00ff', null, ''] });
          assert.deepEqual(await target.kvGetMany(inputKeys), [Buffer.from([0, 255]), null, Buffer.alloc(0)]);
          assert.deepEqual(sentEnvelopes.at(-1).parsed.operation, { op: 'kv_get_many', keys: inputKeys });
          // 64-key upper bound
          const maxKeys = Array.from({ length: 64 }, (_, i) => `k${i}`);
          scriptedReplies.push({ ok: true, result: Array(64).fill(null) });
          assert.equal((await target.kvGetMany(maxKeys)).length, 64);

          const beforeBadBatch = sentEnvelopes.length;
          for (const bad of [
            null, undefined, 'k', new Set(['k']), { 0: 'k', length: 1 },
            Array(1), [null], [1], [Buffer.from('k')], ['\uD800'],
          ]) {
            await assert.rejects(target.kvGetMany(bad), TypeError, `${label} kvGetMany TypeError`);
          }
          for (const bad of [[], Array(65).fill('k'), [''], [tooLongUtf8], ['a'.repeat(1024)]]) {
            await assert.rejects(target.kvGetMany(bad), RangeError, `${label} kvGetMany RangeError`);
          }
          assert.equal(sentEnvelopes.length, beforeBadBatch);

          // --- v0.9 sql / sqlRead optional params and typed values + int64 BigInt decode ---
          const minI64 = -(1n << 63n);
          const maxI64 = (1n << 63n) - 1n;
          for (const method of ['sql', 'sqlRead']) {
            const expectedOpName = method === 'sql' ? 'sql' : 'sql_read';
            scriptedReplies.push(
              { ok: true, result: { columns: ['v'], rows: [[1]] } },
              { ok: true, result: { columns: ['v'], rows: [[1]] } },
              '{"ok":true,"result":{"columns":["a","b","c"],"rows":[[9223372036854775807,-9223372036854775808,42]]}}',
              { ok: true, result: { columns: [], rows: [] } },
            );
            await target[method]('SELECT 1');
            assert.deepEqual(sentEnvelopes.at(-1).parsed.operation, { op: expectedOpName, statement: 'SELECT 1', params: [] });
            await target[method]('SELECT 1', undefined);
            assert.deepEqual(sentEnvelopes.at(-1).parsed.operation.params, []);
            const res = await target[method]('SELECT ?,?,?,?,?,?,?,?', [
              null, true, false, 's', 0, -1.25, maxI64, minI64,
            ]);
            assert.ok(sentEnvelopes.at(-1).raw.includes('9223372036854775807,-9223372036854775808'));
            assert.deepEqual(res.rows, [[maxI64, minI64, 42]]);
            await target[method]('SELECT 1', Array(256).fill(null));
            assert.equal(sentEnvelopes.at(-1).parsed.operation.params.length, 256);

            const beforeBadSql = sentEnvelopes.length;
            for (const badParams of [null, 'x', 123, {}, Array(257).fill(0)]) {
              assert.throws(() => target[method]('SELECT 1', badParams), RangeError);
            }
            for (const badElem of [undefined, {}, [], Buffer.from('a'), Symbol('s')]) {
              assert.throws(() => target[method]('SELECT ?', [badElem]), TypeError);
            }
            for (const badNum of [
              Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY,
              Number.MAX_SAFE_INTEGER + 1, Number.MIN_SAFE_INTEGER - 1,
              minI64 - 1n, maxI64 + 1n,
            ]) {
              assert.throws(() => target[method]('SELECT ?', [badNum]), RangeError);
            }
            assert.equal(sentEnvelopes.length, beforeBadSql);
          }

          // --- v0.9 document and project methods ---
          scriptedReplies.push(
            { ok: true, result: null },
            { ok: true, result: null },
            { ok: true, result: null },
            { ok: true, result: { n: 2 } },
            { ok: true, result: true },
            { ok: true, result: { storage: 'open' } },
            { ok: true, result: { storage: 'open' } },
            { ok: true, result: { data: {} } },
          );
          assert.equal(await target.documentCreate('items', { fields: [] }), null);
          assert.equal(await target.documentInsert('items', '1', { n: 1 }), null);
          assert.equal(await target.documentReplace('items', '1', { n: 2 }), null);
          assert.deepEqual(await target.documentGet('items', '1'), { n: 2 });
          assert.equal(await target.documentDelete('items', '1'), true);
          assert.deepEqual(await target.projectStatus(), { storage: 'open' });
          assert.deepEqual(await target.projectWake(), { storage: 'open' });
          assert.deepEqual(await target.projectUsage(), { data: {} });
          await assert.rejects(
            target.request({ op: 'kv_get', key: 'x'.repeat(MAX_FRAME_BYTES) }),
            RangeError,
          );
        }
        session.close();
        """)

    def test_sharded_kv_and_partitioned_project_options_and_types(self):
        run_node(r"""
        const makeShard = (i, overrides = {}) => new Client(baseOptions({ project: `p${i}`, ...overrides }));
        const shards = [0, 1, 2, 3].map((i) => makeShard(i));

        // --- v0.9 ShardedKv ---
        for (const badLayout of ['', 'Bad', 'a'.repeat(49), null, undefined, 123]) {
          assert.throws(() => new ShardedKv(badLayout, shards), TypeError);
        }
        for (const badShards of [null, [], [shards[0]], Array(257).fill(shards[0]), [shards[0], {}], Array(2)]) {
          assert.throws(() => new ShardedKv('layout-1', badShards), TypeError);
        }
        const shardedInput = [shards[0], shards[1]];
        const sharded = new ShardedKv('layout-1', shardedInput);
        shardedInput.push(shards[2]); // defensive copy
        assert.equal(sharded.kvKeys, undefined);
        assert.equal(sharded.kvGetMany, undefined);
        assert.equal(sharded.kvPutMany, undefined);
        assert.equal(sharded.kvComparePut, undefined);
        assert.equal(sharded.kvCompareDelete, undefined);

        scriptedReplies.push({ ok: true, result: null }, { ok: true, result: 'aa' }, { ok: true, result: null });
        await sharded.kvPut('k1', new Uint8Array([0xaa]));
        assert.equal(sentEnvelopes.at(-1).parsed.kv_layout, 'layout-1');
        assert.deepEqual(await sharded.kvGet('k1'), Buffer.from([0xaa]));
        assert.equal(sentEnvelopes.at(-1).parsed.kv_layout, 'layout-1');
        await sharded.kvDelete('k1');
        assert.equal(sentEnvelopes.at(-1).parsed.kv_layout, 'layout-1');

        for (const badKey of [null, 123, '\uD800']) {
          assert.throws(() => sharded.kvGet(badKey), TypeError);
          assert.throws(() => sharded.kvPut(badKey, Buffer.alloc(0)), TypeError);
          assert.throws(() => sharded.kvDelete(badKey), TypeError);
        }
        for (const badKey of ['', 'a'.repeat(1024), 'é'.repeat(512)]) {
          assert.throws(() => sharded.kvGet(badKey), RangeError);
        }
        assert.throws(() => sharded.kvPut('k1', 'not-bytes'), TypeError);

        // --- v0.9 documentPartitionIndex ---
        const idx = documentPartitionIndex('c'.repeat(128), 'i'.repeat(256), 256);
        assert.ok(Number.isInteger(idx) && idx >= 0 && idx < 256);
        for (const badCount of [1, 0, -2, 257, 2.5, '2', null, undefined]) {
          assert.throws(() => documentPartitionIndex('col', 'id', badCount), RangeError);
        }
        assert.throws(() => documentPartitionIndex(null, 'id', 2), TypeError);
        assert.throws(() => documentPartitionIndex('\uD800', 'id', 2), TypeError);
        assert.throws(() => documentPartitionIndex('', 'id', 2), RangeError);
        assert.throws(() => documentPartitionIndex('a'.repeat(129), 'id', 2), RangeError);
        assert.throws(() => documentPartitionIndex('col', 123, 2), TypeError);
        assert.throws(() => documentPartitionIndex('col', '\uD800', 2), TypeError);
        assert.throws(() => documentPartitionIndex('col', '', 2), RangeError);
        assert.throws(() => documentPartitionIndex('col', 'a'.repeat(257), 2), RangeError);

        // --- v0.9 PartitionedProject constructor ---
        const dupProjectDiffCred = makeShard(0, { credential: 'other', token: 'cd'.repeat(32) });
        for (const bad of [
          null, [], [shards[0]],
          Array.from({ length: 257 }, (_, i) => makeShard(i)),
          [shards[0], {}], Array(2),
          [shards[0], dupProjectDiffCred],
        ]) {
          assert.throws(() => new PartitionedProject(bad), TypeError);
        }
        // Distinct port with same project name is accepted.
        assert.ok(new PartitionedProject([shards[0], makeShard(0, { port: 7444 })]));

        const db = new PartitionedProject(shards);

        // --- v0.9 PartitionedProject single-document routing & validation ---
        resetRecorder();
        scriptedReplies.push(
          { ok: true, result: null },
          { ok: true, result: { n: 1 } },
          { ok: true, result: null },
          { ok: true, result: true },
        );
        assert.equal(await db.documentInsert('items', 'id-1', { n: 1 }), null);
        assert.deepEqual(await db.documentGet('items', 'id-1'), { n: 1 });
        assert.equal(await db.documentReplace('items', 'id-1', { n: 2 }), null);
        assert.equal(await db.documentDelete('items', 'id-1'), true);
        assert.throws(() => db.documentGet('', 'id-1'), RangeError);
        assert.throws(() => db.documentGet('items', '\uD800'), TypeError);

        // --- v0.9 documentGetMany(collection, ids, limits) ---
        resetRecorder();
        assert.deepEqual(await db.documentGetMany('items', []), []);
        assert.deepEqual(await db.documentGetMany('items', [], undefined), []);
        assert.deepEqual(await db.documentGetMany('items', [], {}), []);
        assert.deepEqual(await db.documentGetMany('items', [], { timeoutMs: 1, maxResponseBytes: 2 }), []);
        assert.deepEqual(await db.documentGetMany('items', [], { timeoutMs: 60_000, maxResponseBytes: 8 * 1024 * 1024 }), []);
        assert.equal(sockets.length, 0);

        const doc = { label: 'İpek' };
        const twoDocsSize = Buffer.byteLength(JSON.stringify([doc, doc]));
        scriptedReplies.push({ ok: true, result: doc }, { ok: true, result: doc });
        assert.deepEqual(
          await db.documentGetMany('items', ['a', 'b'], { maxResponseBytes: twoDocsSize }),
          [doc, doc],
        );
        scriptedReplies.push({ ok: true, result: doc }, { ok: true, result: doc });
        await assert.rejects(
          db.documentGetMany('items', ['a', 'b'], { maxResponseBytes: twoDocsSize - 1 }),
          RangeError,
        );

        // Verify documentGetMany timeoutMs option name actually controls shared deadline.
        resetRecorder();
        const origNow = performance.now.bind(performance);
        let now = 0;
        performance.now = () => now;
        try {
          nextConnectMode = 'manual';
          const pending = db.documentGetMany('items', ['a', 'b'], { timeoutMs: 400 });
          now = 400;
          sockets[0].emit('secureConnect');
          await assert.rejects(pending, ConnectError);
        } finally {
          performance.now = origNow;
          nextConnectMode = 'auto';
        }

        // documentGetMany rejections (must open 0 sockets).
        resetRecorder();
        for (const badIds of [null, 'a', new Set(['a']), Array(129).fill('a')]) {
          await assert.rejects(db.documentGetMany('items', badIds), RangeError);
        }
        await assert.rejects(db.documentGetMany('items', ['\uD800']), TypeError);
        await assert.rejects(db.documentGetMany('items', ['']), RangeError);
        await assert.rejects(db.documentGetMany('items', [], null), TypeError);
        for (const badLimits of [
          { timeoutMs: 0 }, { timeoutMs: -1 }, { timeoutMs: 60_001 }, { timeoutMs: 1.5 },
          { timeoutMs: '1000' }, { timeoutMs: null }, { timeoutMs: Number.NaN },
          { maxResponseBytes: 1 }, { maxResponseBytes: 0 }, { maxResponseBytes: 8 * 1024 * 1024 + 1 },
          { maxResponseBytes: 2.5 }, { maxResponseBytes: '1024' }, { maxResponseBytes: null },
        ]) {
          await assert.rejects(db.documentGetMany('items', [], badLimits), RangeError);
        }
        assert.equal(sockets.length, 0);

        // --- v0.9 sqlOn(partitionKey, statement, params = []) ---
        scriptedReplies.push({ ok: true, result: { columns: ['x'], rows: [[1]] } });
        assert.deepEqual(await db.sqlOn('tenant-1', 'SELECT 1'), { columns: ['x'], rows: [[1]] });
        assert.deepEqual(sentEnvelopes.at(-1).parsed.operation, { op: 'sql', statement: 'SELECT 1', params: [] });
        assert.throws(() => db.sqlOn(123, 'SELECT 1'), TypeError);
        assert.throws(() => db.sqlOn('\uD800', 'SELECT 1'), TypeError);
        assert.throws(() => db.sqlOn('', 'SELECT 1'), RangeError);
        assert.throws(() => db.sqlOn('a'.repeat(1024), 'SELECT 1'), RangeError);
        assert.throws(() => db.sqlOn('tenant-1', 'SELECT 1', 'bad'), RangeError);

        // --- v0.9 + post-v0.9 sqlReadAll(statement, params = [], limits) ---
        const row = (i) => ({ columns: ['n'], rows: [[i]] });
        // Default params = [] and default concurrency = 1 (sequential: 1 socket per batch).
        resetRecorder();
        nextConnectMode = 'manual';
        const seq = db.sqlReadAll('SELECT 1');
        for (let i = 0; i < 4; i += 1) {
          assert.equal(sockets.length, i + 1);
          sendReply(sockets[i], row(i));
          await tick();
        }
        assert.deepEqual(await seq, [0, 1, 2, 3].map(row));
        assert.deepEqual(sentEnvelopes[0].parsed.operation, { op: 'sql_read', statement: 'SELECT 1', params: [] });

        // Post-v0.9 concurrency option (width 3 -> batch of 3 then batch of 1; width 4 -> single batch).
        resetRecorder();
        nextConnectMode = 'manual';
        const par3 = db.sqlReadAll('SELECT ?', [7], { concurrency: 3, timeoutMs: 2000, maxResponseBytes: 4096 });
        assert.equal(sockets.length, 3);
        for (let i = 0; i < 3; i += 1) sendReply(sockets[i], row(i));
        await tick();
        assert.equal(sockets.length, 4);
        sendReply(sockets[3], row(3));
        assert.deepEqual(await par3, [0, 1, 2, 3].map(row));

        resetRecorder();
        nextConnectMode = 'manual';
        const par4 = db.sqlReadAll('SELECT 1', undefined, { concurrency: 4 });
        assert.equal(sockets.length, 4);
        for (let i = 0; i < 4; i += 1) sendReply(sockets[i], row(i));
        assert.deepEqual(await par4, [0, 1, 2, 3].map(row));

        // Exact maxResponseBytes boundary + timeoutMs enforcement on sqlReadAll.
        resetRecorder();
        nextConnectMode = 'auto';
        const allRows = [0, 1, 2, 3].map(row);
        const exactBytes = Buffer.byteLength(JSON.stringify(allRows));
        for (const r of allRows) scriptedReplies.push({ ok: true, result: r });
        assert.deepEqual(await db.sqlReadAll('SELECT 1', [], { maxResponseBytes: exactBytes }), allRows);
        for (const r of allRows) scriptedReplies.push({ ok: true, result: r });
        await assert.rejects(db.sqlReadAll('SELECT 1', [], { maxResponseBytes: exactBytes - 1 }), RangeError);

        resetRecorder();
        now = 0;
        performance.now = () => now;
        try {
          nextConnectMode = 'manual';
          const expiring = db.sqlReadAll('SELECT 1', [], { timeoutMs: 250, concurrency: 2 });
          now = 250;
          sockets[0].emit('secureConnect');
          sockets[1].emit('secureConnect');
          await assert.rejects(expiring, ConnectError);
          assert.equal(sentEnvelopes.length, 0);
        } finally {
          performance.now = origNow;
          nextConnectMode = 'auto';
        }

        // sqlReadAll rejections open 0 sockets.
        resetRecorder();
        await assert.rejects(db.sqlReadAll('SELECT 1', 'not-array'), RangeError);
        await assert.rejects(db.sqlReadAll('SELECT ?', [{}]), TypeError);
        await assert.rejects(db.sqlReadAll('SELECT 1', [], null), TypeError);
        for (const badLimits of [
          { timeoutMs: 0 }, { timeoutMs: 60_001 }, { timeoutMs: '100' },
          { maxResponseBytes: 1 }, { maxResponseBytes: 8 * 1024 * 1024 + 1 }, { maxResponseBytes: null },
          { concurrency: 0 }, { concurrency: -1 }, { concurrency: 5 },
          { concurrency: 1.5 }, { concurrency: '2' }, { concurrency: null },
          { concurrency: false }, { concurrency: Number.NaN },
        ]) {
          await assert.rejects(db.sqlReadAll('SELECT 1', [], badLimits), RangeError);
        }
        assert.equal(sockets.length, 0);
        """)


if __name__ == "__main__":
    unittest.main()
