import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { syncBuiltinESMExports } from 'node:module';
import test from 'node:test';
import tls from 'node:tls';
import { Client, ConnectError, PartitionedProject, ResponseUnknownError, ServerError } from './index.js';

function harness(t, count = 9) {
  const sockets = [];
  const writes = [];
  t.mock.method(tls, 'createSecureContext', () => ({}));
  t.mock.method(tls, 'connect', () => {
    const socket = new EventEmitter();
    socket.destroy = () => { socket.destroyed = true; };
    socket.write = (frame) => writes.push(JSON.parse(frame.subarray(4)));
    sockets.push(socket);
    return socket;
  });
  syncBuiltinESMExports();
  t.after(() => {
    t.mock.restoreAll();
    syncBuiltinESMExports();
  });
  const clients = Array.from({ length: count }, (_, i) => new Client({
    host: 'localhost', port: 443, project: 'p' + i, credential: 'test', token: '00'.repeat(32), ca: 'test',
  }));
  return { sockets, writes, client: clients[0], db: new PartitionedProject(clients) };
}

const tick = () => new Promise((resolve) => setImmediate(resolve));
const row = (i) => ({ columns: ['name'], rows: [['İpek' + i]] });
function reply(socket, result, error) {
  socket.emit('secureConnect');
  const body = Buffer.from(JSON.stringify(error ? { ok: false, error } : { ok: true, result }));
  const header = Buffer.alloc(4);
  header.writeUInt32BE(body.length);
  socket.emit('data', Buffer.concat([header, body]));
}

for (const width of [1, 4]) {
  test('partition ordering and bounded sockets at width ' + width, async (t) => {
    const { sockets, writes, db } = harness(t);
    const pending = db.sqlReadAll('SELECT name FROM people', [], width === 1 ? {} : { concurrency: width });
    for (let i = 0; i < 9; i += width) {
      const end = Math.min(i + width, 9);
      assert.equal(sockets.length, end);
      for (let k = end - 1; k >= i; k--) reply(sockets[k], row(k));
      await tick();
    }
    assert.deepEqual(await pending, Array.from({ length: 9 }, (_, i) => row(i)));
    assert.equal(writes.length, 9);
    assert.ok(writes.every(w => w.operation.op === 'sql_read'));
  });
}

test('invalid concurrency opens no connections', async (t) => {
  const { sockets, db } = harness(t);
  for (const concurrency of [null, false, 0, 1.5, 5, '2']) {
    await assert.rejects(db.sqlReadAll('SELECT 1', [], { concurrency }), RangeError);
  }
  assert.equal(sockets.length, 0);
});

test('failed batch drains in partition order and stops further dispatch', async (t) => {
  const { sockets, db } = harness(t);
  const pending = db.sqlReadAll('SELECT 1', [], { concurrency: 3 });
  reply(sockets[2], null, 'busy');
  reply(sockets[1], null, 'forbidden');
  reply(sockets[0], row(0));
  await assert.rejects(pending, e => e instanceof ServerError && e.code === 'forbidden');
  assert.equal(sockets.length, 3);
  assert.ok(sockets.every(s => s.destroyed));
});

test('UTF-8 budget includes array delimiters and commas across batches', async (t) => {
  const { sockets, db } = harness(t, 3);
  const rows = [row(0), row(1), row(2)];
  const size = Buffer.byteLength(JSON.stringify(rows));
  for (const maxResponseBytes of [size, size - 1]) {
    const i = sockets.length;
    const pending = db.sqlReadAll('SELECT 1', [], { concurrency: 2, maxResponseBytes });
    reply(sockets[i], rows[0]);
    reply(sockets[i + 1], rows[1]);
    await tick();
    reply(sockets[i + 2], rows[2]);
    if (maxResponseBytes === size) assert.deepEqual(await pending, rows);
    else await assert.rejects(pending, RangeError);
  }
});

test('a later batch inherits the first deadline', async (t) => {
  const { sockets, writes, db } = harness(t);
  let now = 0;
  t.mock.method(performance, 'now', () => now);
  const pending = db.sqlReadAll('SELECT 1', [], { concurrency: 2, timeoutMs: 1000 });
  now = 900;
  reply(sockets[0], row(0));
  reply(sockets[1], row(1));
  await tick();
  now = 1000;
  for (const socket of sockets.slice(2)) socket.emit('secureConnect');
  await assert.rejects(pending, ConnectError);
  assert.equal(writes.length, 2);
  assert.equal(sockets.length, 4);
});

test('late TLS completion cannot send a failed or expired write', async (t) => {
  const { sockets, writes, client } = harness(t);
  let now = 0;
  t.mock.method(performance, 'now', () => now);
  const first = client.kvDelete('key');
  sockets[0].emit('error', new Error('closed'));
  sockets[0].emit('secureConnect');
  await assert.rejects(first, ConnectError);
  const second = client.kvDelete('key');
  now = 3000;
  sockets[1].emit('secureConnect');
  await assert.rejects(second, ConnectError);
  assert.equal(writes.length, 0);
});

test('synchronous write failure is indeterminate and never retried', async (t) => {
  const { sockets, client } = harness(t);
  const pending = client.kvDelete('key');
  sockets[0].write = () => { throw new Error('write failed'); };
  sockets[0].emit('secureConnect');
  await assert.rejects(pending, ResponseUnknownError);
  assert.equal(sockets.length, 1);
});

test('budget or schema failure stops before the next batch', async (t) => {
  const { sockets, db } = harness(t);
  for (const mismatch of [true, false]) {
    const i = sockets.length;
    const pending = db.sqlReadAll('SELECT 1', [], {
      concurrency: 2, maxResponseBytes: mismatch ? 1024 : 2,
    });
    reply(sockets[i], row(0));
    reply(sockets[i + 1], mismatch ? { columns: ['other'], rows: [] } : row(1));
    await assert.rejects(pending, mismatch ? ResponseUnknownError : RangeError);
    assert.equal(sockets.length, i + 2);
  }
});
