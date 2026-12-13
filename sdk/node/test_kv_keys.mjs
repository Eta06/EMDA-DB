import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { test } from 'node:test';
import { rootCertificates } from 'node:tls';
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
const CA = rootCertificates[0];

function frameJson(payload) {
  return frameRawJson(JSON.stringify(payload));
}

function frameRawJson(text) {
  const body = Buffer.from(text, 'utf8');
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

function encodeClientFrame(operation, kvLayout) {
  const body = Buffer.from(JSON.stringify({
    version: PROTOCOL_VERSION,
    project: 'app',
    credential: 'reader',
    token: TOKEN,
    operation,
    kv_layout: kvLayout,
  }));
  if (body.length > MAX_FRAME_BYTES) {
    throw new RangeError('EMDA-DB request exceeds the frame limit');
  }
  const frame = Buffer.allocUnsafe(4 + body.length);
  frame.writeUInt32BE(body.length);
  body.copy(frame, 4);
  return frame;
}

class StubSocket extends EventEmitter {
  constructor(handler, { chunkSize = null } = {}) {
    super();
    this.handler = handler;
    this.chunkSize = chunkSize;
    this.destroyed = false;
    this.writes = [];
  }

  write(frame) {
    if (this.destroyed) {
      throw new Error('stub socket destroyed');
    }
    this.writes.push(Buffer.from(frame));
    const envelope = parseFrame(frame);
    const reply = this.handler(envelope);
    queueMicrotask(() => {
      if (this.destroyed) return;
      if (reply instanceof Error) {
        this.emit('error', reply);
        return;
      }
      if (reply === null) {
        this.emit('close');
        return;
      }
      if (this.chunkSize && reply.length > this.chunkSize) {
        for (let offset = 0; offset < reply.length; offset += this.chunkSize) {
          if (this.destroyed) return;
          this.emit('data', reply.subarray(offset, offset + this.chunkSize));
        }
      } else {
        this.emit('data', reply);
      }
      // If reply is intentionally truncated (shorter than declared frame length), close stream.
      if (reply.length < 4 || reply.length < 4 + reply.readUInt32BE(0)) {
        this.emit('close');
      }
    });
  }

  destroy() {
    this.destroyed = true;
  }
}

class StubClient extends Client {
  constructor(handler, { connectError = null } = {}) {
    super({
      host: '127.0.0.1',
      port: 7443,
      serverName: 'localhost',
      project: 'app',
      credential: 'reader',
      token: TOKEN,
      ca: CA,
      timeoutMs: 3000,
    });
    this.handler = handler;
    this.connectError = connectError;
    this.requestCalls = [];
  }

  async request(operation, kvLayout) {
    this.requestCalls.push({ operation, kvLayout });
    if (this.connectError) {
      throw this.connectError;
    }
    const frame = encodeClientFrame(operation, kvLayout);
    const socket = new StubSocket(this.handler);
    const session = new Session(socket, 3000, () => frame);
    try {
      return await session.request(operation, kvLayout);
    } finally {
      session.close();
    }
  }

  openStubSession(options) {
    const socket = new StubSocket(this.handler, options);
    const session = new Session(socket, 3000, encodeClientFrame);
    return { session, socket };
  }
}

class MemoryKvStore {
  constructor(keys = [], { maxPageKeys = null } = {}) {
    this.keys = new Set(keys);
    this.maxPageKeys = maxPageKeys;
    this.envelopes = [];
  }

  handle = (envelope) => {
    this.envelopes.push(envelope);
    const { operation } = envelope;
    if (operation.op !== 'kv_keys') {
      return frameJson({ ok: false, error: 'invalid_operation' });
    }
    const prefixBytes = Buffer.from(operation.prefix, 'utf8');
    const afterBytes = operation.after === null ? null : Buffer.from(operation.after, 'utf8');
    const matching = [...this.keys]
      .filter((key) => {
        const bytes = Buffer.from(key, 'utf8');
        if (bytes.length < prefixBytes.length || !bytes.subarray(0, prefixBytes.length).equals(prefixBytes)) {
          return false;
        }
        return afterBytes === null || Buffer.compare(bytes, afterBytes) > 0;
      })
      .sort((left, right) => Buffer.compare(Buffer.from(left, 'utf8'), Buffer.from(right, 'utf8')));
    const cap = this.maxPageKeys === null ? operation.limit : Math.min(operation.limit, this.maxPageKeys);
    const page = matching.slice(0, cap);
    const nextAfter = matching.length > page.length && page.length > 0 ? page[page.length - 1] : null;
    return frameJson({ ok: true, result: { keys: page, next_after: nextAfter } });
  };
}

test('kvKeys is absent from ShardedKv and PartitionedProject', () => {
  assert.equal('kvKeys' in ShardedKv.prototype, false);
  assert.equal('kvKeys' in PartitionedProject.prototype, false);
  const store = new MemoryKvStore();
  const sharded = new ShardedKv('events-v1', [new StubClient(store.handle), new StubClient(store.handle)]);
  assert.equal('kvKeys' in sharded, false);
  assert.equal(sharded.kvKeys, undefined);
});

test('kvKeys wire format, defaults, and Session reuse', async () => {
  const store = new MemoryKvStore(['a/1', 'a/2', 'b/1']);
  const client = new StubClient(store.handle);

  const all = await client.kvKeys();
  assert.deepEqual(all, { keys: ['a/1', 'a/2', 'b/1'], next_after: null });
  assert.equal(store.envelopes.length, 1);
  assert.deepEqual(store.envelopes[0], {
    version: PROTOCOL_VERSION,
    project: 'app',
    credential: 'reader',
    token: TOKEN,
    operation: { op: 'kv_keys', prefix: '', after: null, limit: 64 },
  });
  assert.equal(Object.hasOwn(store.envelopes[0], 'kv_layout'), false);
  assert.equal(client.requestCalls[0].kvLayout, undefined);

  const { session } = client.openStubSession({ chunkSize: 7 });
  try {
    const p1 = await session.kvKeys('a/', undefined, 1);
    const p2 = await session.kvKeys('a/', p1.next_after, 1);
    assert.deepEqual(p1, { keys: ['a/1'], next_after: 'a/1' });
    assert.deepEqual(p2, { keys: ['a/2'], next_after: null });
  } finally {
    session.close();
  }

  assert.equal(store.envelopes.length, 3);
  assert.deepEqual(store.envelopes[1].operation, { op: 'kv_keys', prefix: 'a/', after: null, limit: 1 });
  assert.deepEqual(store.envelopes[2].operation, { op: 'kv_keys', prefix: 'a/', after: 'a/1', limit: 1 });
});

test('kvKeys enforces unsigned UTF-8 byte ordering and reflects live keyspace changes between pages', async () => {
  // Unsigned UTF-8 order differs from both signed int8 order and JS UTF-16 order:
  // 'a' (0x61) < 'z' (0x7a) < 'é' (0xc3) < '€' (0xe2) < '\uE000' (0xee) < '😀' (0xf0).
  // Note: in JS UTF-16, '😀' < '\uE000' (0xD83D < 0xE000), which MUST NOT be used.
  const ordered = ['a', 'z', 'é', '€', '\uE000', '😀'];
  const store = new MemoryKvStore(ordered);
  const client = new StubClient(store.handle);

  const full = await client.kvKeys('', null, 128);
  assert.deepEqual(full, { keys: ordered, next_after: null });

  const page1 = await client.kvKeys('', null, 2);
  assert.deepEqual(page1, { keys: ['a', 'z'], next_after: 'z' });

  // Mutate keyspace between pages (no cross-page snapshot).
  store.keys.add('b');
  store.keys.delete('é');
  store.keys.add('£'); // 0xc2 0xa3, sorts between 'z' and '€'

  const page2 = await client.kvKeys('', page1.next_after, 2);
  assert.deepEqual(page2, { keys: ['£', '€'], next_after: '€' });

  const page3 = await client.kvKeys('', page2.next_after, 2);
  assert.deepEqual(page3, { keys: ['\uE000', '😀'], next_after: null });
});

test('kvKeys supports frame-truncated short pages and exact byte boundaries', async () => {
  const store = new MemoryKvStore(['p/1', 'p/2', 'p/3'], { maxPageKeys: 2 });
  const client = new StubClient(store.handle);

  const page1 = await client.kvKeys('p/', null, 64);
  assert.deepEqual(page1, { keys: ['p/1', 'p/2'], next_after: 'p/2' });
  const page2 = await client.kvKeys('p/', page1.next_after, 64);
  assert.deepEqual(page2, { keys: ['p/3'], next_after: null });

  // Exclusive after === prefix boundary and empty results.
  const boundaryStore = new MemoryKvStore(['p', 'p/1', 'p0']);
  const boundaryClient = new StubClient(boundaryStore.handle);
  assert.deepEqual(await boundaryClient.kvKeys('p', 'p', 64), { keys: ['p/1', 'p0'], next_after: null });
  assert.deepEqual(await boundaryClient.kvKeys('missing/', null, 1), { keys: [], next_after: null });

  // Exact 1023 UTF-8 byte boundaries.
  const maxPrefix = 'é'.repeat(511) + 'a';
  assert.equal(Buffer.byteLength(maxPrefix, 'utf8'), 1023);
  const maxKey = '😀' + 'x'.repeat(1019);
  assert.equal(Buffer.byteLength(maxKey, 'utf8'), 1023);
  const maxStore = new MemoryKvStore([maxPrefix, maxKey]);
  const maxClient = new StubClient(maxStore.handle);
  assert.deepEqual(await maxClient.kvKeys(maxPrefix, null, 1), { keys: [maxPrefix], next_after: null });
  assert.deepEqual(await maxClient.kvKeys(maxPrefix, maxPrefix, 1), { keys: [], next_after: null });
  assert.deepEqual(await maxClient.kvKeys('😀', '😀', 128), { keys: [maxKey], next_after: null });
});

test('kvKeys validates inputs before sending and keeps Session open on invalid arguments', async () => {
  const store = new MemoryKvStore(['a/1']);
  const client = new StubClient(store.handle);

  const invalidCases = [
    // prefix validation
    [[null, null, 64], TypeError],
    [[123, null, 64], TypeError],
    [[Buffer.from('a/'), null, 64], TypeError],
    [['\uD800', null, 64], TypeError],
    [['a'.repeat(1024), null, 64], RangeError],
    [['é'.repeat(512), null, 64], RangeError],
    // after validation
    [['', '', 64], RangeError],
    [['a/', '', 64], RangeError],
    [['a/', 123, 64], TypeError],
    [['a/', true, 64], TypeError],
    [['a/', 'a/\uD800', 64], TypeError],
    [['a/', 'a/' + 'x'.repeat(1022), 64], RangeError],
    [['😀', '😀' + 'x'.repeat(1020), 64], RangeError],
    [['a/', 'a', 64], RangeError],
    [['a/', 'b/1', 64], RangeError],
    // limit validation
    [['', null, 0], RangeError],
    [['', null, -1], RangeError],
    [['', null, 129], RangeError],
    [['', null, 1.5], RangeError],
    [['', null, Number.NaN], RangeError],
    [['', null, Number.POSITIVE_INFINITY], RangeError],
    [['', null, true], RangeError],
    [['', null, false], RangeError],
    [['', null, '64'], RangeError],
    [['', null, null], RangeError],
    [['', null, 64n], RangeError],
  ];

  for (const [args, errorType] of invalidCases) {
    await assert.rejects(client.kvKeys(...args), errorType);
  }
  assert.equal(client.requestCalls.length, 0);
  assert.equal(store.envelopes.length, 0);

  const { session, socket } = client.openStubSession();
  try {
    for (const [args, errorType] of invalidCases) {
      await assert.rejects(session.kvKeys(...args), errorType);
    }
    assert.equal(socket.writes.length, 0);
    assert.equal(socket.destroyed, false);
    assert.deepEqual(await session.kvKeys('a/'), { keys: ['a/1'], next_after: null });
    assert.equal(socket.writes.length, 1);
  } finally {
    session.close();
  }
});

test('kvKeys strictly validates responses and retires Session on malformed pages', async () => {
  const cases = [
    ['null_result', ['', null, 2], frameJson({ ok: true, result: null })],
    ['array_result', ['', null, 2], frameJson({ ok: true, result: [] })],
    ['missing_keys', ['', null, 2], frameJson({ ok: true, result: { next_after: null } })],
    ['missing_next_after', ['', null, 2], frameJson({ ok: true, result: { keys: [] } })],
    ['extra_field', ['', null, 2], frameJson({ ok: true, result: { keys: [], next_after: null, extra: 1 } })],
    ['keys_not_array', ['', null, 2], frameJson({ ok: true, result: { keys: 'a', next_after: null } })],
    ['exceeds_limit', ['', null, 2], frameJson({ ok: true, result: { keys: ['a', 'b', 'c'], next_after: null } })],
    ['non_string_key', ['', null, 2], frameJson({ ok: true, result: { keys: ['a', 1], next_after: null } })],
    ['null_key', ['', null, 2], frameJson({ ok: true, result: { keys: [null], next_after: null } })],
    ['empty_key', ['', null, 2], frameJson({ ok: true, result: { keys: [''], next_after: null } })],
    ['oversized_ascii_key', ['', null, 2], frameJson({ ok: true, result: { keys: ['a'.repeat(1024)], next_after: null } })],
    ['oversized_utf8_key', ['', null, 2], frameJson({ ok: true, result: { keys: ['é'.repeat(512)], next_after: null } })],
    ['lone_surrogate_key', ['', null, 2], frameRawJson('{"ok":true,"result":{"keys":["\\uD800"],"next_after":null}}')],
    ['outside_prefix', ['a/', null, 2], frameJson({ ok: true, result: { keys: ['a/1', 'b/1'], next_after: null } })],
    ['equals_after', ['a/', 'a/1', 2], frameJson({ ok: true, result: { keys: ['a/1', 'a/2'], next_after: null } })],
    ['before_after_ascii', ['a/', 'a/2', 2], frameJson({ ok: true, result: { keys: ['a/1'], next_after: null } })],
    ['before_after_utf8', ['', '😀', 2], frameJson({ ok: true, result: { keys: ['\uE000'], next_after: null } })],
    ['duplicate_key', ['', null, 3], frameJson({ ok: true, result: { keys: ['a', 'a'], next_after: null } })],
    ['descending_ascii', ['', null, 3], frameJson({ ok: true, result: { keys: ['b', 'a'], next_after: null } })],
    ['prefix_order_reversed', ['', null, 3], frameJson({ ok: true, result: { keys: ['a/10', 'a/1'], next_after: null } })],
    ['signed_byte_trap', ['', null, 3], frameJson({ ok: true, result: { keys: ['é', 'z'], next_after: null } })],
    ['utf16_vs_utf8_trap', ['', null, 3], frameJson({ ok: true, result: { keys: ['😀', '\uE000'], next_after: null } })],
    ['next_after_number', ['', null, 2], frameJson({ ok: true, result: { keys: ['a'], next_after: 1 } })],
    ['next_after_on_empty', ['', null, 2], frameJson({ ok: true, result: { keys: [], next_after: 'a' } })],
    ['next_after_not_last', ['', null, 2], frameJson({ ok: true, result: { keys: ['a', 'b'], next_after: 'a' } })],
    ['next_after_unknown_key', ['', null, 2], frameJson({ ok: true, result: { keys: ['a', 'b'], next_after: 'c' } })],
    ['next_after_empty_str', ['', null, 2], frameJson({ ok: true, result: { keys: ['a'], next_after: '' } })],
  ];

  for (const [name, args, rawFrame] of cases) {
    let calls = 0;
    const client = new StubClient(() => {
      calls += 1;
      return rawFrame;
    });
    await assert.rejects(client.kvKeys(...args), ResponseUnknownError, `client case ${name}`);
    assert.equal(calls, 1, `client case ${name} must not retry`);

    let sessionCalls = 0;
    const sessionClient = new StubClient(() => {
      sessionCalls += 1;
      return rawFrame;
    });
    const { session, socket } = sessionClient.openStubSession();
    await assert.rejects(session.kvKeys(...args), ResponseUnknownError, `session case ${name}`);
    assert.equal(sessionCalls, 1, `session case ${name} must not retry`);
    assert.equal(socket.destroyed, true, `session case ${name} must retire socket`);
    await assert.rejects(session.kvKeys(...args), ConnectError, `session case ${name} must stay closed`);
    assert.equal(sessionCalls, 1);
  }
});

test('kvKeys never retries on ConnectError, ServerError, or truncated frames', async () => {
  // ConnectError before send.
  const failingClient = new StubClient(() => frameJson({ ok: true, result: { keys: [], next_after: null } }), {
    connectError: new ConnectError('refused'),
  });
  await assert.rejects(failingClient.kvKeys(), ConnectError);
  assert.equal(failingClient.requestCalls.length, 1);

  // ServerError: never retries, preserves code, keeps session usable.
  const replies = [
    frameJson({ ok: false, error: 'forbidden' }),
    frameJson({ ok: false, error: 'busy' }),
    frameJson({ ok: true, result: { keys: ['a'], next_after: null } }),
  ];
  let seen = 0;
  const serverErrorClient = new StubClient(() => replies[seen++]);
  await assert.rejects(
    serverErrorClient.kvKeys('secret/'),
    (error) => error instanceof ServerError && error.code === 'forbidden',
  );
  assert.equal(seen, 1);

  const { session } = serverErrorClient.openStubSession();
  try {
    await assert.rejects(
      session.kvKeys(),
      (error) => error instanceof ServerError && error.code === 'busy',
    );
    assert.equal(seen, 2);
    assert.deepEqual(await session.kvKeys(), { keys: ['a'], next_after: null });
    assert.equal(seen, 3);
  } finally {
    session.close();
  }

  // Truncated frame: ResponseUnknownError, never retries, retires session.
  let truncCalls = 0;
  const truncClient = new StubClient(() => {
    truncCalls += 1;
    return Buffer.from([0, 0, 0, 10, 0x7b, 0x22]);
  });
  await assert.rejects(truncClient.kvKeys(), ResponseUnknownError);
  assert.equal(truncCalls, 1);

  const { session: brokenSession } = truncClient.openStubSession();
  await assert.rejects(brokenSession.kvKeys(), ResponseUnknownError);
  assert.equal(truncCalls, 2);
  await assert.rejects(brokenSession.kvKeys(), ConnectError);
  assert.equal(truncCalls, 2);
});

test('kvGet accepts large canonical values and retires malformed sessions without retry', async () => {
  const large = Buffer.alloc(130816, 0xab);
  for (const value of [null, Buffer.alloc(0), large]) {
    const client = new StubClient(() => frameJson({ ok: true, result: value?.toString('hex') ?? null }));
    const { session, socket } = client.openStubSession();
    assert.deepEqual(await session.kvGet('key'), value);
    assert.equal(socket.destroyed, false);
    session.close();
  }
  for (const result of ['ff ', 'AA', 'a', '00\n', '0g', 0, {}, large.toString('hex') + 'zz']) {
    const client = new StubClient(() => frameJson({ ok: true, result }));
    const { session, socket } = client.openStubSession();
    await assert.rejects(session.kvGet('key'), ResponseUnknownError);
    assert.equal(socket.destroyed, true);
    await assert.rejects(session.kvGet('key'), ConnectError);
    assert.equal(socket.writes.length, 1);
  }
});

test('protocol refusals preserve the error code and close before another send', async () => {
  for (const error of ['invalid_request', 'unsupported_version']) {
    const client = new StubClient(() => frameJson({ ok: false, error }));
    const { session, socket } = client.openStubSession();
    await assert.rejects(session.kvGet('key'), e => e instanceof ServerError && e.code === error);
    assert.equal(socket.destroyed, true);
    await assert.rejects(session.kvGet('key'), ConnectError);
    assert.equal(socket.writes.length, 1);
  }
});

test('write results are strict and retire malformed sessions without retry', async () => {
  const bytes = Buffer.from('v');
  for (const [method, args, result] of [
    ['kvPut', ['k', bytes], false],
    ['kvDelete', ['k'], true],
    ['kvComparePut', ['k', null, bytes], 0],
    ['kvCompareDelete', ['k', bytes], {}],
    ['documentCreate', ['c', {}], []],
    ['documentInsert', ['c', 'id', {}], ''],
    ['documentReplace', ['c', 'id', {}], true],
    ['documentDelete', ['c', 'id'], null],
    ['documentDelete', ['c', 'id'], 1],
  ]) {
    const client = new StubClient(() => frameJson({ ok: true, result }));
    await assert.rejects(client[method](...args), ResponseUnknownError);
    assert.equal(client.requestCalls.length, 1);
    const { session, socket } = client.openStubSession();
    await assert.rejects(session[method](...args), ResponseUnknownError);
    assert.equal(socket.destroyed, true);
    await assert.rejects(session.kvPut('next', bytes), ConnectError);
    assert.equal(socket.writes.length, 1);
  }
});

test('write refusal and document delete booleans keep the session open', async () => {
  const replies = [{ ok: false, error: 'limit' }, { ok: true, result: true }, { ok: true, result: false }];
  const client = new StubClient(() => frameJson(replies.shift()));
  const { session, socket } = client.openStubSession();
  await assert.rejects(session.kvPut('k', Buffer.from('v')), e => e instanceof ServerError && e.code === 'limit');
  assert.equal(await session.documentDelete('c', 'id'), true);
  assert.equal(await session.documentDelete('c', 'id'), false);
  assert.equal(socket.writes.length, 3);
  session.close();
});

test('a malformed write closes the session before the next microtask can send', async () => {
  const client = new StubClient(() => frameJson({ ok: true, result: false }));
  const { session, socket } = client.openStubSession();
  const first = session.kvDelete('k');
  const next = Promise.resolve().then(() => session.kvDelete('another'));
  await assert.rejects(first, ResponseUnknownError);
  await assert.rejects(next, ConnectError);
  assert.equal(socket.writes.length, 1);
});

test('kvGetMany preserves order and validates inputs before sending', async () => {
  const seen = [];
  const client = new StubClient(({ operation }) => {
    seen.push(operation);
    const values = new Map([['ç', '00ff'], ['empty', '']]);
    return frameJson({ ok: true, result: operation.keys.map(key => values.get(key) ?? null) });
  });
  const keys = ['ç', 'missing', 'empty', 'ç'];
  const value = Buffer.from([0, 255]);
  assert.deepEqual(await client.kvGetMany(keys), [value, null, Buffer.alloc(0), value]);
  const { session } = client.openStubSession();
  try {
    for (const invalid of ['k', [], Array(65).fill('k'), [''], [1], ['\uD800'], ['é'.repeat(512)], Array(2)]) {
      await assert.rejects(session.kvGetMany(invalid), e => e instanceof TypeError || e instanceof RangeError);
    }
    assert.deepEqual(seen, [{ op: 'kv_get_many', keys }]);
    assert.deepEqual(await session.kvGetMany(Array(64).fill('é'.repeat(511) + 'x')), Array(64).fill(null));
    assert.equal(seen.length, 2);
  } finally {
    session.close();
  }
});

test('kvGetMany retires malformed sessions without retry', async () => {
  for (const result of [null, 'ff', [], [null], Array(3).fill(null), [null, 1], ['', 'FF'],
    ['a', null], ['ff ', null], ['ff'.repeat(130048), '00']]) {
    const client = new StubClient(() => frameJson({ ok: true, result }));
    const { session, socket } = client.openStubSession();
    const first = session.kvGetMany(['a', 'b']);
    const next = Promise.resolve().then(() => session.kvGetMany(['a']));
    await assert.rejects(first, ResponseUnknownError);
    await assert.rejects(next, ConnectError);
    assert.equal(socket.destroyed, true);
    await assert.rejects(session.kvGetMany(['a']), ConnectError);
    assert.equal(socket.writes.length, 1);
  }
});
