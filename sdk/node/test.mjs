import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { createServer } from 'node:tls';
import { test } from 'node:test';
import {
  Client, ConnectError, PartitionedProject, ResponseUnknownError, ServerError, ShardedKv,
  documentPartitionIndex,
} from './index.js';

test('an explicit server CRL cannot silently disable revocation checks', () => {
  const options = { host: 'localhost', port: 7443, project: 'app', credential: 'reader',
    token: 'a'.repeat(64), ca: 'unused' };
  for (const serverCrl of [undefined, null, false, 0, '', Buffer.alloc(0), [], Array(1), [''], [{}]]) {
    assert.throws(() => new Client({ ...options, serverCrl }), /nonempty PEM server CRL/);
  }
  assert.throws(() => new Client({ ...options, serverCrl: 'malformed' }));
});

test('Node client exercises all service models over hybrid TLS', { timeout: 20_000 }, async (t) => {
  const directory = mkdtempSync(join(tmpdir(), 'emda-node-'));
  let process;
  t.after(async () => {
    if (process && process.exitCode === null && process.signalCode === null) {
      process.kill('SIGTERM');
      await once(process, 'exit');
    }
    rmSync(directory, { recursive: true, force: true });
  });
  const dataRoot = join(directory, 'projects');
  mkdirSync(dataRoot, { mode: 0o700 });
  const cert = join(directory, 'cert.pem');
  const key = join(directory, 'key.pem');
  const tlsConfig = join(directory, 'tls.cnf');
  writeFileSync(tlsConfig, `[req]
distinguished_name=dn
prompt=no
x509_extensions=extensions
[dn]
CN=localhost
[extensions]
subjectAltName=DNS:localhost
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
`);
  execFileSync('openssl', [
    'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1',
    '-pkeyopt', 'ec_param_enc:named_curve', '-nodes', '-days', '1',
    '-config', tlsConfig, '-keyout', key, '-out', cert,
  ], { stdio: 'ignore' });
  const token = '01'.repeat(32);
  const project = (id, secret, kvShard) => ({
    id, max_in_flight: 4, max_live_keys_per_store: 128,
    data_log_bytes: 65536, sql_log_bytes: 65536, kv_shard: kvShard, credentials: [{
      id: 'operator', role: 'admin', expires_unix_seconds: 4102444800,
      token_sha256: createHash('sha256').update(Buffer.from(secret, 'hex')).digest('hex'),
    }],
  });
  const shardTokens = ['02'.repeat(32), '03'.repeat(32)];
  const partitionToken = '04'.repeat(32);
  const config = join(directory, 'server.json');
  writeFileSync(config, JSON.stringify({
    bind: '127.0.0.1:0', data_root: dataRoot, tls_cert: cert, tls_key: key,
    max_connections: 8, timeout_ms: 3000, projects: [
      project('app', token),
      project('app-other', partitionToken),
      ...shardTokens.map((secret, index) => project(`part-${index}`, secret,
        { layout: 'partition-1', index, count: 2 })),
    ],
  }));

  process = spawn(resolve(globalThis.process.env.EMDA_SERVER ?? '../../target/debug/emda-server'),
    [config], { stdio: ['ignore', 'pipe', 'inherit'] });
  const lines = createInterface({ input: process.stdout });
  const [ready] = await Promise.race([
    once(lines, 'line'),
    once(process, 'exit').then(([status]) => { throw Error(`Server exited during startup (${status})`); }),
  ]);
  lines.close();
  const match = /^READY 127\.0\.0\.1:(\d+)$/.exec(ready);
  assert.ok(match);
  const options = {
    host: '127.0.0.1', port: Number(match[1]), serverName: 'localhost',
    project: 'app', credential: 'operator', token, ca: readFileSync(cert),
  };
  const client = new Client(options);
  assert.equal((await client.projectStatus()).storage, 'open');
  assert.deepEqual(await client.projectWake(), { storage: 'open' });
  assert.equal(await client.kvGet('key'), null);
  const bytes = Buffer.from([0, 1, 255]);
  const shardClients = shardTokens.map((secret, index) =>
    new Client({ ...options, project: `part-${index}`, token: secret }));
  const sharded = new ShardedKv('partition-1', shardClients);
  await sharded.kvPut('alpha', bytes);
  await sharded.kvPut('çığ', Buffer.from('other'));
  assert.deepEqual(await shardClients[0].kvGet('alpha', 'partition-1'), bytes);
  assert.equal((await shardClients[1].kvGet('çığ', 'partition-1')).toString(), 'other');
  await assert.rejects(shardClients[1].kvGet('alpha', 'partition-1'),
    (error) => error instanceof ServerError && error.code === 'wrong_shard');
  assert.throws(() => sharded.kvGet('\uD800'), TypeError);
  await client.kvComparePut('conditional', null, bytes);
  const conflict = (error) => error instanceof ServerError && error.code === 'conflict';
  await assert.rejects(client.kvComparePut('conditional', null, bytes), conflict);
  await client.kvComparePut('conditional', bytes, Buffer.alloc(0));
  await assert.rejects(client.kvCompareDelete('conditional', bytes), conflict);
  await client.kvCompareDelete('conditional', Buffer.alloc(0));
  assert.equal(await client.kvGet('conditional'), null);
  await assert.rejects(client.kvCompareDelete('conditional', null), TypeError);
  await client.kvPut('key', bytes);
  assert.ok((await client.projectUsage()).data.records_file_bytes > 0);
  assert.deepEqual(await client.kvGet('key'), bytes);
  assert.deepEqual(await client.kvGetMany(['key', 'missing', 'key']), [bytes, null, bytes]);
  assert.equal(await client.kvPutMany([['key', Buffer.alloc(0)], ['peer', bytes]]), null);
  const batchSession = await client.openSession();
  try {
    assert.deepEqual(await batchSession.kvGetMany(['key', 'peer']), [Buffer.alloc(0), bytes]);
    assert.equal(await batchSession.kvPutMany([['key', bytes], ['peer', Buffer.alloc(0)]]), null);
    assert.deepEqual(await batchSession.kvGetMany(['key', 'peer']), [bytes, Buffer.alloc(0)]);
  } finally {
    batchSession.close();
  }
  await client.kvDelete('peer');
  await client.kvDelete('key');
  assert.equal(await client.kvGet('key'), null);
  await client.documentCreate('people', { fields: [] });
  await client.documentInsert('people', '1', { name: 'Emir' });
  assert.deepEqual(await client.documentGet('people', '1'), { name: 'Emir' });
  await client.documentReplace('people', '1', { name: 'Pınar' });
  assert.deepEqual(await client.documentGet('people', '1'), { name: 'Pınar' });
  await client.documentDelete('people', '1');
  assert.equal(await client.documentGet('people', '1'), null);
  await client.sql('CREATE TABLE measurements (id INT PRIMARY KEY, reading INT)');
  await client.sql('INSERT INTO measurements VALUES (?, ?), (?, ?)', [
    1, 9223372036854775807n, 2, -9223372036854775808n,
  ]);
  assert.deepEqual((await client.sql('SELECT reading FROM measurements ORDER BY id')).rows,
    [[9223372036854775807n], [-9223372036854775808n]]);
  const other = new Client({ ...options, project: 'app-other', token: partitionToken });
  await other.documentCreate('people', { fields: [] });
  await other.sql('CREATE TABLE measurements (id INT PRIMARY KEY, reading INT)');
  await other.sql('INSERT INTO measurements VALUES (1, 42)');
  const partitioned = new PartitionedProject([client, other]);
  const id = 'İpek/∞';
  const placement = documentPartitionIndex('people', id, 2);
  await partitioned.documentInsert('people', id, { name: id });
  assert.deepEqual(await [client, other][placement].documentGet('people', id), { name: id });
  assert.equal(await [client, other][1 - placement].documentGet('people', id), null);
  assert.deepEqual(await partitioned.documentGetMany('people', [id, 'missing']), [{ name: id }, null]);
  await assert.rejects(partitioned.sqlReadAll('DELETE FROM measurements'),
    (error) => error instanceof ServerError && error.code === 'invalid_operation');
  assert.deepEqual((await partitioned.sqlReadAll('SELECT reading FROM measurements ORDER BY id'))
    .map((result) => result.rows), [[[9223372036854775807n], [-9223372036854775808n]], [[42]]]);
  await assert.rejects(partitioned.sqlReadAll('SELECT reading FROM measurements', [], { maxResponseBytes: 2 }), RangeError);
  assert.deepEqual((await partitioned.sqlReadAll(
    'SELECT reading FROM measurements WHERE id >= ? ORDER BY id', [1], { concurrency: 2 },
  )).map((result) => result.rows), [[[9223372036854775807n], [-9223372036854775808n]], [[42]]]);
  await assert.rejects(partitioned.sqlReadAll('DELETE FROM measurements', [], { concurrency: 2 }),
    (error) => error instanceof ServerError && error.code === 'invalid_operation');
  assert.throws(() => client.sql('SELECT ?', [Number.MAX_SAFE_INTEGER + 1]), RangeError);
  await assert.rejects(new Client({ ...options, token: '02'.repeat(32) }).projectStatus(),
    (error) => error instanceof ServerError && error.code === 'unauthorized');
  await assert.rejects(new Client({ ...options, serverName: 'invalid.example' }).projectStatus(), ConnectError);

  const session = await client.openSession();
  try {
    await session.kvPut('node-session', bytes);
    await session.kvPut('node-İzmir', bytes);
    const page = await client.kvKeys('node-', null, 1);
    assert.deepEqual(page, { keys: ['node-session'], next_after: 'node-session' });
    assert.deepEqual(await session.kvKeys('node-', page.next_after, 1),
      { keys: ['node-İzmir'], next_after: null });
    const pending = session.kvGet('node-session');
    await assert.rejects(session.kvGet('node-session'), ConnectError);
    assert.deepEqual(await pending, bytes);
    await assert.rejects(session.sqlRead('DELETE FROM measurements'),
      (error) => error instanceof ServerError && error.code === 'invalid_operation');
    assert.deepEqual((await session.sqlRead('SELECT reading FROM measurements ORDER BY id')).rows,
      [[9223372036854775807n], [-9223372036854775808n]]);
    assert.deepEqual(await client.kvGet('node-session'), bytes);
  } finally {
    session.close();
  }
  await assert.rejects(session.kvGet('node-session'), ConnectError);

  const partial = createServer({
    cert: options.ca, key: readFileSync(key), minVersion: 'TLSv1.3',
    ecdhCurve: 'X25519MLKEM768', ciphers: 'TLS_AES_256_GCM_SHA384',
    ALPNProtocols: ['emda-session-v1'],
  }, (socket) => {
    socket.on('error', () => socket.destroy());
    socket.once('data', () => socket.end(Buffer.from([0, 0, 0, 8, 0x7b])));
  });
  partial.listen(0, '127.0.0.1');
  await once(partial, 'listening');
  t.after(() => new Promise((done) => partial.close(done)));
  const truncated = new Client({ ...options, port: partial.address().port });
  await assert.rejects(truncated.projectStatus(), ResponseUnknownError);
  const broken = await truncated.openSession();
  try {
    await assert.rejects(broken.kvPut('uncertain', bytes), ResponseUnknownError);
    await assert.rejects(broken.kvGet('uncertain'), ConnectError);
  } finally {
    broken.close();
  }
});
