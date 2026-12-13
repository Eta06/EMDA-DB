import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { syncBuiltinESMExports } from 'node:module';
import { test } from 'node:test';
import tls from 'node:tls';
import {
  Client,
  ConnectError,
  MAX_FRAME_BYTES,
  PROTOCOL_VERSION,
  PartitionedProject,
  ResponseUnknownError,
  ServerError,
  Session,
  ShardedKv,
} from './index.js';

const TOKEN = 'ab'.repeat(32);

function frameJson(payload) {
  return frameRaw(Buffer.from(JSON.stringify(payload), 'utf8'));
}

function frameRaw(body) {
  const frame = Buffer.allocUnsafe(4 + body.length);
  frame.writeUInt32BE(body.length);
  body.copy(frame, 4);
  return frame;
}

function parseFrame(frame) {
  assert.ok(frame.length >= 4, 'request frame missing 4-byte header');
  const length = frame.readUInt32BE(0);
  assert.equal(frame.length, 4 + length, 'request frame length mismatch');
  return JSON.parse(frame.subarray(4).toString('utf8'));
}

function tlsHarness(t, handler, { chunkSize = null, connectError = null, project = 'app', credential = 'writer' } = {}) {
  const sockets = [];
  const frames = [];
  const envelopes = [];

  t.mock.method(tls, 'createSecureContext', () => ({}));
  t.mock.method(tls, 'connect', (options) => {
    const socket = new EventEmitter();
    socket.alpnProtocol = options.ALPNProtocols?.[0] ?? false;
    socket.destroyed = false;
    socket.writes = [];
    socket.setNoDelay = () => {};
    socket.destroy = () => { socket.destroyed = true; };
    socket.write = (frame) => {
      if (socket.destroyed) throw new Error('socket destroyed');
      const copy = Buffer.from(frame);
      socket.writes.push(copy);
      frames.push(copy);
      const envelope = parseFrame(copy);
      envelopes.push(envelope);
      const reply = handler(envelope, socket);
      queueMicrotask(() => {
        if (socket.destroyed) return;
        if (reply instanceof Error) {
          socket.emit('error', reply);
          return;
        }
        if (reply === null) {
          socket.emit('close');
          return;
        }
        if (chunkSize && reply.length > chunkSize) {
          for (let offset = 0; offset < reply.length; offset += chunkSize) {
            if (socket.destroyed) return;
            socket.emit('data', reply.subarray(offset, offset + chunkSize));
          }
        } else {
          socket.emit('data', reply);
        }
        if (reply.length < 4 || reply.length < 4 + reply.readUInt32BE(0)) {
          socket.emit('close');
        }
      });
    };
    sockets.push(socket);
    queueMicrotask(() => {
      if (socket.destroyed) return;
      if (connectError) {
        socket.emit('error', connectError);
      } else {
        socket.emit('secureConnect');
      }
    });
    return socket;
  });
  syncBuiltinESMExports();
  t.after(() => {
    t.mock.restoreAll();
    syncBuiltinESMExports();
  });

  const client = new Client({
    host: '127.0.0.1',
    port: 7443,
    serverName: 'localhost',
    project,
    credential,
    token: TOKEN,
    ca: 'unused',
    timeoutMs: 3000,
  });
  return { client, sockets, frames, envelopes };
}

test('kvPutMany is unsharded only (absent from ShardedKv and PartitionedProject)', (t) => {
  assert.equal(typeof Client.prototype.kvPutMany, 'function');
  assert.equal(typeof Session.prototype.kvPutMany, 'function');
  assert.equal('kvPutMany' in ShardedKv.prototype, false);
  assert.equal('kvPutMany' in PartitionedProject.prototype, false);

  const { client: c1 } = tlsHarness(t, () => frameJson({ ok: true, result: null }), { project: 'p1' });
  const c2 = new Client({
    host: '127.0.0.1',
    port: 7443,
    serverName: 'localhost',
    project: 'p2',
    credential: 'writer',
    token: TOKEN,
    ca: 'unused',
  });
  const sharded = new ShardedKv('layout-1', [c1, c2]);
  const partitioned = new PartitionedProject([c1, c2]);
  assert.equal('kvPutMany' in sharded, false);
  assert.equal(sharded.kvPutMany, undefined);
  assert.equal('kvPutMany' in partitioned, false);
  assert.equal(partitioned.kvPutMany, undefined);
});

test('kvPutMany wire format, order, lowercase hex, subarray views, and Session reuse', async (t) => {
  const { client, sockets, frames, envelopes } = tlsHarness(
    t,
    () => frameJson({ ok: true, result: null }),
    { chunkSize: 7, project: 'p/"🐈', credential: 'op\\\n' },
  );

  const allBytes = Buffer.from(Array.from({ length: 256 }, (_, i) => i));
  const backing = Buffer.from([0x99, 0x00, 0xab, 0xcd, 0xff, 0x88]);
  const subarray = new Uint8Array(backing.buffer, backing.byteOffset + 1, 4);
  const emptySubarray = new Uint8Array(backing.buffer, backing.byteOffset + 2, 0);
  const maxKey = 'é'.repeat(511) + 'x';
  assert.equal(Buffer.byteLength(maxKey, 'utf8'), 1023);

  const entries = [
    ['z/key', allBytes],
    ['a/\x00"\\', subarray],
    ['e\u0301', emptySubarray],
    ['\u00e9', Buffer.from('nfc')],
    [maxKey, new Uint8Array([0x0f])],
  ];
  assert.equal(await client.kvPutMany(entries), null);
  assert.equal(envelopes.length, 1);
  assert.equal(Object.hasOwn(envelopes[0], 'kv_layout'), false);
  const expectedEnvelope = {
    version: PROTOCOL_VERSION,
    project: 'p/"🐈',
    credential: 'op\\\n',
    token: TOKEN,
    operation: {
      op: 'kv_put_many',
      entries: [
        { key: 'z/key', value_hex: allBytes.toString('hex') },
        { key: 'a/\x00"\\', value_hex: '00abcdff' },
        { key: 'e\u0301', value_hex: '' },
        { key: '\u00e9', value_hex: Buffer.from('nfc').toString('hex') },
        { key: maxKey, value_hex: '0f' },
      ],
    },
  };
  assert.deepEqual(envelopes[0], expectedEnvelope);
  assert.deepEqual(frames[0], frameJson(expectedEnvelope));
  for (const item of envelopes[0].operation.entries) {
    assert.equal(item.value_hex, item.value_hex.toLowerCase());
  }

  // Session reuse with 64 unique 1023-byte keys.
  const prefix = 'K\x00' + 'é'.repeat(509) + 'z';
  const fullBatch = Array.from({ length: 64 }, (_, i) => [
    `${prefix}${String(i).padStart(2, '0')}`,
    Buffer.from([i]),
  ]);
  assert.ok(fullBatch.every(([k]) => Buffer.byteLength(k, 'utf8') === 1023));

  const session = await client.openSession();
  try {
    assert.equal(await session.kvPutMany(fullBatch), null);
    assert.equal(await session.kvPutMany([['solo', Buffer.alloc(0)]]), null);
    assert.equal(sockets[1].destroyed, false);
  } finally {
    session.close();
  }
  assert.equal(envelopes.length, 3);
  assert.equal(envelopes[1].operation.entries.length, 64);
  assert.deepEqual(envelopes[2].operation, {
    op: 'kv_put_many',
    entries: [{ key: 'solo', value_hex: '' }],
  });
});

test('kvPutMany validates inputs before sending and keeps Session open', async (t) => {
  const { client, sockets, envelopes } = tlsHarness(t, () => frameJson({ ok: true, result: null }));
  const buf = Buffer.from('v');

  const sparseEntries = [['a', buf], , ['b', buf]];
  const sparsePair = ['a'];
  sparsePair.length = 2;

  const customIter = [['a', buf]];
  customIter[Symbol.iterator] = () => {
    throw new Error('should not invoke Symbol.iterator');
  };

  const typeErrors = [
    null,
    undefined,
    'ab',
    buf,
    123,
    { a: buf },
    new Map([['a', buf]]),
    new Set([['a', buf]]),
    Array(2),
    sparseEntries,
    [{ key: 'a', value: buf }],
    ['ab'],
    [null],
    [123],
    [Array(2)],
    [sparsePair],
    [[null, buf]],
    [[123, buf]],
    [[buf, buf]],
    [['\uD800', buf]],
    [['k', 'str']],
    [['k', null]],
    [['k', undefined]],
    [['k', [1, 2]]],
    [['k', new ArrayBuffer(4)]],
    [['k', new Uint16Array([1])]],
    [['k', new DataView(new ArrayBuffer(4))]],
  ];

  const rangeErrors = [
    [],
    Array.from({ length: 65 }, (_, i) => [`k${i}`, Buffer.alloc(0)]),
    [[]],
    [['k']],
    [['k', buf, 'extra']],
    [['', buf]],
    [['a'.repeat(1024), buf]],
    [['é'.repeat(512), buf]],
    [['dup', buf], ['dup', Buffer.from('2')]],
    [['a', buf], ['b', buf], ['a', buf]],
    [['çığ', buf], ['çığ', buf]],
  ];

  for (const bad of typeErrors) {
    await assert.rejects(client.kvPutMany(bad), TypeError);
  }
  for (const bad of rangeErrors) {
    await assert.rejects(client.kvPutMany(bad), RangeError);
  }
  assert.equal(sockets.length, 0);
  assert.equal(envelopes.length, 0);

  const session = await client.openSession();
  try {
    for (const bad of typeErrors) {
      await assert.rejects(session.kvPutMany(bad), TypeError);
    }
    for (const bad of rangeErrors) {
      await assert.rejects(session.kvPutMany(bad), RangeError);
    }
    assert.equal(envelopes.length, 0);
    assert.equal(sockets[0].destroyed, false);
    assert.equal(await session.kvPutMany(customIter), null);
  } finally {
    session.close();
  }
  assert.equal(envelopes.length, 1);
  assert.deepEqual(envelopes[0].operation, {
    op: 'kv_put_many',
    entries: [{ key: 'a', value_hex: buf.toString('hex') }],
  });
});

test('kvPutMany enforces exact full frame limit and early value cap without closing Session', async (t) => {
  const { client, sockets, frames, envelopes } = tlsHarness(t, () => frameJson({ ok: true, result: null }));

  const baseEnvelope = {
    version: PROTOCOL_VERSION,
    project: 'app',
    credential: 'writer',
    token: TOKEN,
    operation: {
      op: 'kv_put_many',
      entries: [{ key: 'ç/🐈', value_hex: '' }, { key: 'b', value_hex: '' }],
    },
  };
  let overhead = Buffer.byteLength(JSON.stringify(baseEnvelope), 'utf8');
  const keyA = baseEnvelope.operation.entries[0].key + 'x'.repeat(overhead % 2);
  overhead += overhead % 2;
  const remainingHex = MAX_FRAME_BYTES - overhead;
  assert.equal(remainingHex % 2, 0);
  const totalBytes = remainingHex / 2;
  const firstLen = Math.floor(totalBytes / 2);
  const secondLen = totalBytes - firstLen;
  const firstVal = Buffer.alloc(firstLen, 0x12);
  const secondVal = Buffer.alloc(secondLen, 0x34);

  // Client rejects oversized batch without opening a socket.
  await assert.rejects(client.kvPutMany([[keyA + 'y', firstVal], ['b', secondVal]]), RangeError);
  await assert.rejects(client.kvPutMany([['a', Buffer.alloc(65536)], ['b', Buffer.alloc(65536)]]), RangeError);
  await assert.rejects(client.kvPutMany([['a', Buffer.alloc(100000)], ['b', Buffer.alloc(40000)]]), RangeError);
  assert.equal(sockets.length, 0);

  const session = await client.openSession();
  try {
    await assert.rejects(session.kvPutMany([[keyA + 'y', firstVal], ['b', secondVal]]), RangeError);
    await assert.rejects(session.kvPutMany([['a', Buffer.alloc(65536)], ['b', Buffer.alloc(65536)]]), RangeError);
    await assert.rejects(session.kvPutMany([['a', Buffer.alloc(100000)], ['b', Buffer.alloc(40000)]]), RangeError);
    assert.equal(envelopes.length, 0);
    assert.equal(sockets[0].destroyed, false);

    assert.equal(await session.kvPutMany([[keyA, firstVal], ['b', secondVal]]), null);
  } finally {
    session.close();
  }
  assert.equal(envelopes.length, 1);
  assert.equal(frames[0].length, MAX_FRAME_BYTES + 4);
  baseEnvelope.operation.entries = [
    { key: keyA, value_hex: firstVal.toString('hex') },
    { key: 'b', value_hex: secondVal.toString('hex') },
  ];
  assert.deepEqual(frames[0], frameJson(baseEnvelope));
});

test('kvPutMany retires Session on malformed ACK before next microtask without retry or fallback', async (t) => {
  const entries = [['a', Buffer.from('1')], ['b', Buffer.from('2')]];
  const malformedReplies = [
    frameJson({ ok: true, result: false }),
    frameJson({ ok: true, result: true }),
    frameJson({ ok: true, result: 0 }),
    frameJson({ ok: true, result: '' }),
    frameJson({ ok: true, result: [] }),
    frameJson({ ok: true, result: {} }),
    frameJson({ ok: true }),
    frameRaw(Buffer.from('{"ok":true,"result":null}')).subarray(0, 12),
    frameRaw(Buffer.from('{"ok":true,"result":null}{}')),
  ];

  for (const reply of malformedReplies) {
    const seenOps = [];
    const { client, sockets } = tlsHarness(t, (env) => {
      seenOps.push(env.operation.op);
      return reply;
    });

    await assert.rejects(client.kvPutMany(entries), ResponseUnknownError);
    assert.deepEqual(seenOps, ['kv_put_many']);
    assert.equal(sockets.length, 1);

    const session = await client.openSession();
    const first = session.kvPutMany(entries);
    const next = Promise.resolve().then(() => session.kvPutMany(entries));
    await assert.rejects(first, ResponseUnknownError);
    await assert.rejects(next, ConnectError);
    assert.equal(sockets[1].destroyed, true);
    await assert.rejects(session.kvPutMany(entries), ConnectError);
    assert.equal(sockets[1].writes.length, 1);
    assert.deepEqual(seenOps, ['kv_put_many', 'kv_put_many']);
  }
});

test('kvPutMany server and transport errors never retry or fall back', async (t) => {
  const entries = [['a', Buffer.from('1')], ['b', Buffer.from('2')]];

  for (const code of ['forbidden', 'limit', 'busy', 'read_only', 'conflict', 'wrong_shard']) {
    const replies = [frameJson({ ok: false, error: code }), frameJson({ ok: true, result: null })];
    const seenOps = [];
    const { client, sockets } = tlsHarness(t, (env) => {
      seenOps.push(env.operation.op);
      return replies.shift();
    });
    const session = await client.openSession();
    try {
      await assert.rejects(session.kvPutMany(entries), (err) => err instanceof ServerError && err.code === code);
      assert.equal(sockets[0].destroyed, false);
      assert.equal(await session.kvPutMany(entries), null);
    } finally {
      session.close();
    }
    assert.deepEqual(seenOps, ['kv_put_many', 'kv_put_many']);
  }

  for (const code of ['invalid_request', 'unsupported_version']) {
    const seenOps = [];
    const { client, sockets } = tlsHarness(t, (env) => {
      seenOps.push(env.operation.op);
      return frameJson({ ok: false, error: code });
    });
    const session = await client.openSession();
    await assert.rejects(session.kvPutMany(entries), (err) => err instanceof ServerError && err.code === code);
    assert.equal(sockets[0].destroyed, true);
    await assert.rejects(session.kvPutMany(entries), ConnectError);
    assert.deepEqual(seenOps, ['kv_put_many']);
  }

  {
    const { client, sockets } = tlsHarness(t, () => frameJson({ ok: true, result: null }), {
      connectError: new Error('ECONNREFUSED'),
    });
    await assert.rejects(client.kvPutMany(entries), ConnectError);
    assert.equal(sockets.length, 1);
  }

  {
    const { client, sockets } = tlsHarness(t, () => new Error('ECONNRESET'));
    const session = await client.openSession();
    await assert.rejects(session.kvPutMany(entries), ResponseUnknownError);
    assert.equal(sockets[0].destroyed, true);
    await assert.rejects(session.kvPutMany(entries), ConnectError);
    assert.equal(sockets[0].writes.length, 1);
  }
});
