import { createHash } from 'node:crypto';
import { isIP } from 'node:net';
import { checkServerIdentity, connect, createSecureContext } from 'node:tls';

export const PROTOCOL_VERSION = 1;
export const MAX_FRAME_BYTES = 256 * 1024;
function validKvLayout(layout) {
  return typeof layout === 'string' && layout.length >= 1 && layout.length <= 48
    && !/[^a-z0-9-]/.test(layout);
}

export class ConnectError extends Error {
  name = 'ConnectError';
}

export class ResponseUnknownError extends Error {
  name = 'ResponseUnknownError';
}

export class ServerError extends Error {
  name = 'ServerError';

  constructor(code) {
    super(code);
    this.code = code;
  }
}

const decodeUtf8 = new TextDecoder('utf-8', { fatal: true });
const isDecimalInteger = /^-?(?:0|[1-9][0-9]*)$/;
const minSqlInt = -(1n << 63n);
const maxSqlInt = (1n << 63n) - 1n;
const partitionIdentity = Symbol('partitionIdentity');
const requestBefore = Symbol('requestBefore');

function encodeSqlValue(value) {
  if (typeof value === 'bigint') {
    if (value < minSqlInt || value > maxSqlInt) {
      throw new RangeError('SQL integer exceeds the signed 64-bit range');
    }
    return JSON.rawJSON(value.toString());
  }
  if (typeof value === 'number') {
    if (!Number.isFinite(value) || (Number.isInteger(value) && !Number.isSafeInteger(value))) {
      throw new RangeError('Use bigint for large SQL integers and finite numbers for SQL reals');
    }
    return value;
  }
  if (value === null || typeof value === 'boolean' || typeof value === 'string') {
    return value;
  }
  throw new TypeError('SQL arguments must be null, numbers, bigint, booleans or strings');
}

function decodeResponse(buffer) {
  const envelope = JSON.parse(decodeUtf8.decode(buffer), (_key, value, context) => {
    if (typeof value === 'number' && Number.isInteger(value) && !Number.isSafeInteger(value)
        && isDecimalInteger.test(context.source)) {
      return BigInt(context.source);
    }
    return value;
  });
  if (envelope?.ok === true && Object.hasOwn(envelope, 'result')) {
    return envelope.result;
  }
  if (envelope?.ok === false && typeof envelope.error === 'string'
      && /^[a-z_]{1,48}$/.test(envelope.error)) {
    throw new ServerError(envelope.error);
  }
  throw new Error('Invalid EMDA-DB response envelope');
}

export class Client {
  #options;
  #tls;

  constructor({ host, port, serverName = host, project, credential, token, ca, timeoutMs = 3000 }) {
    if (typeof host !== 'string' || !host || typeof serverName !== 'string' || !serverName
        || !Number.isInteger(port) || port < 1 || port > 65535
        || !Number.isInteger(timeoutMs) || timeoutMs < 1 || timeoutMs > 60_000
        || typeof project !== 'string' || typeof credential !== 'string'
        || typeof token !== 'string' || !/^[0-9a-fA-F]{64}$/.test(token) || !ca) {
      throw new TypeError('Invalid EMDA-DB connection options');
    }
    this.#options = { host, port, serverName, project, credential, token, timeoutMs };
    this.#tls = createSecureContext({
      ca,
      minVersion: 'TLSv1.3',
      maxVersion: 'TLSv1.3',
      ecdhCurve: 'X25519MLKEM768',
      ciphers: 'TLS_AES_256_GCM_SHA384',
    });
  }

  async request(operation, kvLayout) {
    return this[requestBefore](operation, kvLayout, performance.now() + this.#options.timeoutMs);
  }

  [partitionIdentity]() {
    const { host, port, project } = this.#options;
    return JSON.stringify([host, port, project]);
  }

  async [requestBefore](operation, kvLayout, deadline) {
    const { host, port, serverName, project, credential, token, timeoutMs } = this.#options;
    deadline = Math.min(deadline, performance.now() + timeoutMs);
    if (kvLayout !== undefined && !validKvLayout(kvLayout)) {
      throw new TypeError('Invalid KV shard layout');
    }
    const body = Buffer.from(JSON.stringify({
      version: PROTOCOL_VERSION, project, credential, token, operation, kv_layout: kvLayout,
    }));
    if (body.length > MAX_FRAME_BYTES) {
      throw new RangeError('EMDA-DB request exceeds the frame limit');
    }
    const frame = Buffer.allocUnsafe(4 + body.length);
    frame.writeUInt32BE(body.length);
    body.copy(frame, 4);
    const remaining = Math.ceil(deadline - performance.now());
    if (remaining <= 0) throw new ConnectError('EMDA-DB request deadline expired');
    return new Promise((resolve, reject) => {
      const socket = connect({
        host,
        port,
        servername: isIP(serverName) ? undefined : serverName,
        checkServerIdentity: (_name, cert) => checkServerIdentity(serverName, cert),
        secureContext: this.#tls,
        rejectUnauthorized: true,
      });
      const header = Buffer.alloc(4);
      let headerBytes = 0;
      let response;
      let responseBytes = 0;
      let sent = false;
      let settled = false;

      function finish(error, value) {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        socket.destroy();
        if (error) reject(error);
        else resolve(value);
      }

      function transportFailure(cause) {
        const kind = sent ? ResponseUnknownError : ConnectError;
        finish(new kind(sent ? 'EMDA-DB response unknown' : 'EMDA-DB connection failed', { cause }));
      }

      const timer = setTimeout(() => transportFailure(new Error('Deadline expired')), remaining);
      socket.on('error', transportFailure);
      socket.on('close', () => transportFailure(new Error('Connection closed')));
      socket.once('secureConnect', () => {
        sent = true;
        socket.write(frame);
      });
      socket.on('data', (chunk) => {
        if (settled) return;
        if (headerBytes < 4) {
          const remaining = Math.min(4 - headerBytes, chunk.length);
          chunk.copy(header, headerBytes, 0, remaining);
          headerBytes += remaining;
          chunk = chunk.subarray(remaining);
          if (headerBytes < 4) return;
          const size = header.readUInt32BE();
          if (size < 1 || size > MAX_FRAME_BYTES) {
            transportFailure(new Error('Invalid EMDA-DB response size'));
            return;
          }
          response = Buffer.allocUnsafe(size);
        }
        if (chunk.length > response.length - responseBytes) {
          transportFailure(new Error('Unexpected bytes after EMDA-DB response'));
          return;
        }
        chunk.copy(response, responseBytes);
        responseBytes += chunk.length;
        if (responseBytes !== response.length) return;
        try {
          finish(null, decodeResponse(response));
        } catch (error) {
          if (error instanceof ServerError) finish(error);
          else transportFailure(error);
        }
      });
    });
  }

  projectStatus() {
    return this.request({ op: 'project_status' });
  }

  projectUsage() {
    return this.request({ op: 'project_usage' });
  }

  async kvGet(key, kvLayout) {
    const result = await this.request({ op: 'kv_get', key }, kvLayout);
    if (result === null) return result;
    if (typeof result !== 'string' || result.length % 2 || !/^[0-9a-f]*$/.test(result)) {
      throw new ResponseUnknownError('Invalid EMDA-DB KV response');
    }
    return Buffer.from(result, 'hex');
  }

  kvPut(key, value, kvLayout) {
    if (!(value instanceof Uint8Array)) throw new TypeError('KV value must be bytes');
    if (value.byteLength > MAX_FRAME_BYTES / 2) throw new RangeError('KV value exceeds the frame limit');
    return this.request({ op: 'kv_put', key, value_hex: Buffer.from(value).toString('hex') }, kvLayout);
  }

  kvDelete(key, kvLayout) {
    return this.request({ op: 'kv_delete', key }, kvLayout);
  }

  documentCreate(collection, schema) {
    return this.request({ op: 'document_create', collection, schema });
  }

  documentGet(collection, id) {
    return this.request({ op: 'document_get', collection, id });
  }

  documentInsert(collection, id, document) {
    return this.request({ op: 'document_insert', collection, id, document });
  }

  documentReplace(collection, id, document) {
    return this.request({ op: 'document_replace', collection, id, document });
  }

  documentDelete(collection, id) {
    return this.request({ op: 'document_delete', collection, id });
  }

  sql(statement, params = []) {
    return this.request(sqlOperation('sql', statement, params));
  }

  sqlRead(statement, params = []) {
    return this.request(sqlOperation('sql_read', statement, params));
  }
}

function sqlOperation(op, statement, params) {
  if (!Array.isArray(params) || params.length > 256) throw new RangeError('Invalid SQL parameter list');
  return { op, statement, params: params.map(encodeSqlValue) };
}

function utf8Field(value, max) {
  if (typeof value !== 'string' || !value.isWellFormed()) {
    throw new TypeError('Partition identifiers must be valid Unicode strings');
  }
  const encoded = Buffer.from(value, 'utf8');
  if (encoded.length < 1 || encoded.length > max) {
    throw new RangeError('Invalid partition identifier length');
  }
  return encoded;
}

function hashIndex(hash, count) {
  return Number(hash.digest().readBigUInt64BE() % BigInt(count));
}

export class ShardedKv {
  #layout;
  #shards;

  constructor(layout, shards) {
    if (!validKvLayout(layout)) {
      throw new TypeError('Invalid KV shard layout');
    }
    if (!Array.isArray(shards) || shards.length < 2 || shards.length > 256
        || [...shards].some((client) => !(client instanceof Client))) {
      throw new TypeError('Expected 2 to 256 clients in shard-index order');
    }
    this.#layout = layout;
    this.#shards = [...shards];
  }

  #route(key) {
    return this.#shards[hashIndex(createHash('sha256').update(utf8Field(key, 1023)), this.#shards.length)];
  }

  kvGet(key) {
    return this.#route(key).kvGet(key, this.#layout);
  }

  kvPut(key, value) {
    return this.#route(key).kvPut(key, value, this.#layout);
  }

  kvDelete(key) {
    return this.#route(key).kvDelete(key, this.#layout);
  }
}

export function documentPartitionIndex(collection, id, count) {
  if (!Number.isInteger(count) || count < 2 || count > 256) {
    throw new RangeError('Invalid document partition count');
  }
  const hash = createHash('sha256');
  const length = Buffer.alloc(2);
  for (const field of [utf8Field(collection, 128), utf8Field(id, 256)]) {
    length.writeUInt16BE(field.length);
    hash.update(length).update(field);
  }
  return hashIndex(hash, count);
}

class PartitionReadBudget {
  constructor({ timeoutMs = 10_000, maxResponseBytes = 1024 * 1024 } = {}) {
    if (!Number.isInteger(timeoutMs) || timeoutMs < 1 || timeoutMs > 60_000
        || !Number.isInteger(maxResponseBytes) || maxResponseBytes < 2 || maxResponseBytes > 8 * 1024 * 1024) {
      throw new RangeError('Invalid partition read limits');
    }
    this.deadline = performance.now() + timeoutMs;
    this.left = maxResponseBytes - 2;
    this.first = true;
  }

  async request(shard, operation) {
    const result = await shard[requestBefore](operation, undefined, this.deadline);
    this.left -= Buffer.byteLength(JSON.stringify(result, (_key, value) => (
      typeof value === 'bigint' ? JSON.rawJSON(value.toString()) : value
    ))) + Number(!this.first);
    if (this.left < 0) throw new RangeError('Partition read exceeds the response limit');
    this.first = false;
    return result;
  }
}

export class PartitionedProject {
  #shards;

  constructor(shards) {
    if (!Array.isArray(shards) || shards.length < 2 || shards.length > 256
        || [...shards].some((client) => !(client instanceof Client))) {
      throw new TypeError('Expected 2 to 256 clients in partition order');
    }
    if (new Set(shards.map((shard) => shard[partitionIdentity]())).size !== shards.length) {
      throw new TypeError('Project partitions must have distinct worker projects');
    }
    this.#shards = [...shards];
  }

  #document(collection, id) {
    return this.#shards[documentPartitionIndex(collection, id, this.#shards.length)];
  }

  documentGet(collection, id) {
    return this.#document(collection, id).documentGet(collection, id);
  }

  documentInsert(collection, id, document) {
    return this.#document(collection, id).documentInsert(collection, id, document);
  }

  documentReplace(collection, id, document) {
    return this.#document(collection, id).documentReplace(collection, id, document);
  }

  documentDelete(collection, id) {
    return this.#document(collection, id).documentDelete(collection, id);
  }

  async documentGetMany(collection, ids, limits) {
    if (!Array.isArray(ids) || ids.length > 128) throw new RangeError('Expected at most 128 document IDs');
    const keys = [...ids];
    const clients = keys.map((id) => this.#document(collection, id));
    const budget = new PartitionReadBudget(limits);
    const results = [];
    for (const [index, shard] of clients.entries()) {
      results.push(await budget.request(shard, { op: 'document_get', collection, id: keys[index] }));
    }
    return results;
  }

  sqlOn(partitionKey, statement, params = []) {
    const index = hashIndex(createHash('sha256').update(utf8Field(partitionKey, 1023)), this.#shards.length);
    return this.#shards[index].sql(statement, params);
  }

  async sqlReadAll(statement, params = [], limits) {
    const operation = sqlOperation('sql_read', statement, params);
    const budget = new PartitionReadBudget(limits);
    const results = [];
    for (const shard of this.#shards) {
      const result = await budget.request(shard, operation);
      if (!Array.isArray(result?.columns)
          || (results.length && JSON.stringify(result.columns) !== JSON.stringify(results[0].columns))) {
        throw new ResponseUnknownError('Invalid or inconsistent partition query columns');
      }
      results.push(result);
    }
    return results;
  }
}
