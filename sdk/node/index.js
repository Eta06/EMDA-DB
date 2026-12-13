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
const checkedRequest = Symbol('checkedRequest');
const sessionProtocol = 'emda-session-v1';
const maxSessionRequests = 8192;
const maxKvKeyBytes = 1023;
const maxKvKeysLimit = 128;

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

class ResponseFrame {
  #header = Buffer.alloc(4);
  #headerBytes = 0;
  #body;
  #bodyBytes = 0;

  push(chunk) {
    if (this.#headerBytes < 4) {
      const length = Math.min(4 - this.#headerBytes, chunk.length);
      chunk.copy(this.#header, this.#headerBytes, 0, length);
      this.#headerBytes += length;
      chunk = chunk.subarray(length);
      if (this.#headerBytes < 4) return undefined;
      const size = this.#header.readUInt32BE();
      if (size < 1 || size > MAX_FRAME_BYTES) {
        throw new Error('Invalid EMDA-DB response size');
      }
      this.#body = Buffer.allocUnsafe(size);
    }
    if (chunk.length > this.#body.length - this.#bodyBytes) {
      throw new Error('Unexpected bytes after EMDA-DB response');
    }
    chunk.copy(this.#body, this.#bodyBytes);
    this.#bodyBytes += chunk.length;
    return this.#bodyBytes === this.#body.length ? this.#body : undefined;
  }
}

function writeResult(op, result) {
  const valid = op === 'document_delete' ? typeof result === 'boolean' : result === null;
  if (!valid) throw new ResponseUnknownError('Invalid EMDA-DB write response');
  return result;
}

function decodeKvValue(result) {
  if (result === null) return result;
  if (typeof result !== 'string' || result.length % 2 || !/^[0-9a-f]*$/.test(result)) {
    throw new ResponseUnknownError('Invalid EMDA-DB KV response');
  }
  return Buffer.from(result, 'hex');
}

class OperationMethods {
  projectStatus() {
    return this.request({ op: 'project_status' });
  }

  projectWake() {
    return this.request({ op: 'project_wake' });
  }

  projectUsage() {
    return this.request({ op: 'project_usage' });
  }

  /**
   * List live KV keys with `prefix` in unsigned UTF-8 byte order.
   *
   * Pages are not backed by a cross-page snapshot: keys added, updated, or
   * deleted between pages may appear or disappear on subsequent pages.
   * Never retries.
   */
  async kvKeys(prefix = '', after = null, limit = 64) {
    const query = validateKvKeysQuery(prefix, after, limit);
    const result = await this.request(query.operation);
    try {
      return validateKvKeysResult(result, query);
    } catch (error) {
      if (this instanceof Session) this.close();
      throw error;
    }
  }

  async kvGet(key, kvLayout) {
    return this[checkedRequest]({ op: 'kv_get', key }, kvLayout, decodeKvValue);
  }

  async kvGetMany(keys) {
    if (!Array.isArray(keys)) throw new TypeError('KV keys must be an array');
    if (keys.length < 1 || keys.length > 64) throw new RangeError('Expected 1–64 KV keys');
    const batch = [...keys];
    for (const key of batch) validateKvUtf8(key, { allowEmpty: false, label: 'KV key' });
    return this[checkedRequest]({ op: 'kv_get_many', keys: batch }, undefined, result => {
      if (!Array.isArray(result) || result.length !== batch.length) {
        throw new ResponseUnknownError('Invalid EMDA-DB KV batch response');
      }
      const values = result.map(decodeKvValue);
      if (values.reduce((n, v) => n + (v?.length ?? 0), 0) > 127 * 1024) {
        throw new ResponseUnknownError('Oversized EMDA-DB KV batch response');
      }
      return values;
    });
  }

  async [checkedRequest](operation, kvLayout, validate) {
    return validate(await this.request(operation, kvLayout));
  }

  #writeRequest(operation, kvLayout) {
    return this[checkedRequest](operation, kvLayout, result => writeResult(operation.op, result));
  }

  kvPut(key, value, kvLayout) {
    if (!(value instanceof Uint8Array)) throw new TypeError('KV value must be bytes');
    if (value.byteLength > MAX_FRAME_BYTES / 2) throw new RangeError('KV value exceeds the frame limit');
    return this.#writeRequest({ op: 'kv_put', key, value_hex: Buffer.from(value).toString('hex') }, kvLayout);
  }

  async kvPutMany(entries) {
    return this.#writeRequest(kvPutManyOperation(entries));
  }

  async kvComparePut(key, expected, value) {
    if (!(value instanceof Uint8Array)) throw new TypeError('KV value must be bytes');
    if (value.byteLength > MAX_FRAME_BYTES / 2) throw new RangeError('KV value exceeds the frame limit');
    return this.#compare(key, expected, value);
  }

  async kvCompareDelete(key, expected) {
    return this.#compare(key, expected, null);
  }

  async #compare(key, expected, value) {
    if (!(expected instanceof Uint8Array) && !(expected === null && value !== null)) {
      throw new TypeError('Expected KV value must be bytes');
    }
    const expected_sha256 = expected === null ? 'missing' : createHash('sha256').update(expected).digest('hex');
    const operation = value === null
      ? { op: 'kv_compare_delete', key, expected_sha256 }
      : { op: 'kv_compare_put', key, expected_sha256, value_hex: Buffer.from(value).toString('hex') };
    await this.#writeRequest(operation);
  }

  kvDelete(key, kvLayout) {
    return this.#writeRequest({ op: 'kv_delete', key }, kvLayout);
  }

  documentCreate(collection, schema) {
    return this.#writeRequest({ op: 'document_create', collection, schema });
  }

  documentGet(collection, id) {
    return this.request({ op: 'document_get', collection, id });
  }

  documentInsert(collection, id, document) {
    return this.#writeRequest({ op: 'document_insert', collection, id, document });
  }

  documentReplace(collection, id, document) {
    return this.#writeRequest({ op: 'document_replace', collection, id, document });
  }

  documentDelete(collection, id) {
    return this.#writeRequest({ op: 'document_delete', collection, id });
  }

  sql(statement, params = []) {
    return this.request(sqlOperation('sql', statement, params));
  }

  sqlRead(statement, params = []) {
    return this.request(sqlOperation('sql_read', statement, params));
  }
}

export class Client extends OperationMethods {
  #options;
  #tls;

  constructor(options) {
    super();
    const { host, port, serverName = host, project, credential, token, ca, timeoutMs = 3000 } = options;
    let crl;
    if ('serverCrl' in options) {
      const value = options.serverCrl;
      crl = Array.isArray(value) ? Array.from(value) : [value];
      if (!crl.length || crl.some(item =>
        !(typeof item === 'string' || Buffer.isBuffer(item)) || !item.length)) {
        throw new TypeError('Expected a nonempty PEM server CRL or array of CRLs');
      }
    }
    if (typeof host !== 'string' || !host || typeof serverName !== 'string' || !serverName
        || !Number.isInteger(port) || port < 1 || port > 65535
        || !Number.isInteger(timeoutMs) || timeoutMs < 1 || timeoutMs > 60_000
        || typeof project !== 'string' || typeof credential !== 'string'
        || typeof token !== 'string' || !/^[0-9a-fA-F]{64}$/.test(token) || !ca) {
      throw new TypeError('Invalid EMDA-DB connection options');
    }
    this.#options = { host, port, serverName, project, credential, token, timeoutMs };
    this.#tls = createSecureContext({
      ca, crl,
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

  async openSession() {
    const deadline = performance.now() + this.#options.timeoutMs;
    return new Promise((resolve, reject) => {
      const socket = this.#connect([sessionProtocol]);
      socket.setNoDelay();
      let settled = false;
      const fail = (cause) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        socket.destroy();
        reject(new ConnectError(cause.message, { cause }));
      };
      const onClose = () => fail(new Error('Connection closed'));
      const timer = setTimeout(() => fail(new Error('Deadline expired')),
        Math.max(0, Math.ceil(deadline - performance.now())));
      socket.on('error', fail);
      socket.on('close', onClose);
      socket.once('secureConnect', () => {
        if (settled) return;
        if (performance.now() >= deadline) {
          fail(new Error('EMDA-DB session connection deadline expired'));
          return;
        }
        if (socket.alpnProtocol !== sessionProtocol) {
          fail(new Error('Server did not negotiate an EMDA-DB session'));
          return;
        }
        settled = true;
        clearTimeout(timer);
        socket.off('error', fail);
        socket.off('close', onClose);
        resolve(new Session(socket, this.#options.timeoutMs,
          (operation, kvLayout) => this.#encodeRequest(operation, kvLayout)));
      });
    });
  }

  #connect(ALPNProtocols) {
    const { host, port, serverName } = this.#options;
    return connect({
      host,
      port,
      servername: isIP(serverName) ? undefined : serverName,
      checkServerIdentity: (_name, cert) => checkServerIdentity(serverName, cert),
      secureContext: this.#tls,
      rejectUnauthorized: true,
      ALPNProtocols,
    });
  }

  #encodeRequest(operation, kvLayout) {
    const { project, credential, token } = this.#options;
    if (kvLayout !== undefined && !validKvLayout(kvLayout)) {
      throw new TypeError('Invalid KV shard layout');
    }
    const body = JSON.stringify({
      version: PROTOCOL_VERSION, project, credential, token, operation, kv_layout: kvLayout,
    });
    const length = Buffer.byteLength(body, 'utf8');
    if (length > MAX_FRAME_BYTES) {
      throw new RangeError('EMDA-DB request exceeds the frame limit');
    }
    const frame = Buffer.allocUnsafe(4 + length);
    frame.writeUInt32BE(length);
    if (frame.write(body, 4, 'utf8') !== length) {
      throw new Error('Incomplete EMDA-DB request encoding');
    }
    return frame;
  }

  async [requestBefore](operation, kvLayout, deadline) {
    deadline = Math.min(deadline, performance.now() + this.#options.timeoutMs);
    const frame = this.#encodeRequest(operation, kvLayout);
    const remaining = Math.ceil(deadline - performance.now());
    if (remaining <= 0) throw new ConnectError('EMDA-DB request deadline expired');
    return new Promise((resolve, reject) => {
      const socket = this.#connect();
      const response = new ResponseFrame();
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
        if (settled) return;
        // A delayed TLS handshake can complete before the overdue timer runs.
        if (performance.now() >= deadline) return transportFailure(new Error('Deadline expired'));
        sent = true;
        try {
          socket.write(frame);
        } catch (cause) {
          transportFailure(cause);
        }
      });
      socket.on('data', (chunk) => {
        if (settled) return;
        try {
          const body = response.push(chunk);
          if (body) finish(null, decodeResponse(body));
        } catch (error) {
          if (error instanceof ServerError) finish(error);
          else transportFailure(error);
        }
      });
    });
  }
}

export class Session extends OperationMethods {
  #socket;
  #timeoutMs;
  #encodeRequest;
  #remaining = maxSessionRequests;
  #pending;
  #closed = false;

  constructor(socket, timeoutMs, encodeRequest) {
    super();
    this.#socket = socket;
    this.#timeoutMs = timeoutMs;
    this.#encodeRequest = encodeRequest;
    socket.on('data', (chunk) => this.#read(chunk));
    socket.on('error', (cause) => this.#retire(cause));
    socket.on('close', () => this.#retire(new Error('Connection closed')));
  }

  request(operation, kvLayout) {
    return this[checkedRequest](operation, kvLayout);
  }

  async [checkedRequest](operation, kvLayout, validate) {
    if (this.#closed) throw new ConnectError('EMDA-DB session closed');
    if (this.#pending) throw new ConnectError('EMDA-DB session exchange already in progress');
    const deadline = performance.now() + this.#timeoutMs;
    const frame = this.#encodeRequest(operation, kvLayout);
    // Encoding may run a caller's toJSON method.
    if (this.#closed) throw new ConnectError('EMDA-DB session closed');
    if (this.#pending) throw new ConnectError('EMDA-DB session exchange already in progress');
    const remaining = Math.ceil(deadline - performance.now());
    if (remaining <= 0) throw new ConnectError('EMDA-DB request deadline expired');
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => this.#retire(new Error('Deadline expired')), remaining);
      this.#pending = { resolve, reject, timer, validate, response: new ResponseFrame() };
      this.#remaining -= 1;
      try {
        this.#socket.write(frame);
      } catch (cause) {
        this.#retire(cause);
      }
    });
  }

  close() {
    this.#retire(new Error('Session closed by caller'));
  }

  #finish(error, value) {
    const { resolve, reject, timer } = this.#pending;
    this.#pending = undefined;
    clearTimeout(timer);
    if (error) reject(error);
    else resolve(value);
    if (this.#remaining === 0) this.close();
  }

  #retire(cause) {
    if (this.#closed) return;
    this.#closed = true;
    if (this.#pending) this.#finish(new ResponseUnknownError('EMDA-DB response unknown', { cause }));
    this.#socket.destroy();
  }

  #read(chunk) {
    if (!this.#pending) {
      this.#retire(new Error('Unexpected bytes while EMDA-DB session is idle'));
      return;
    }
    try {
      const body = this.#pending.response.push(chunk);
      if (body) {
        const result = decodeResponse(body);
        const { validate } = this.#pending;
        // Validate before clearing the pending exchange so another send cannot slip through.
        this.#finish(null, validate ? validate(result) : result);
      }
    } catch (cause) {
      if (cause instanceof ServerError) {
        this.#finish(cause);
        // A protocol refusal can be followed immediately by TLS shutdown.
        if (cause.code === 'invalid_request' || cause.code === 'unsupported_version') this.close();
      } else this.#retire(cause);
    }
  }
}


function validateKvUtf8(value, { allowEmpty, label }) {
  if (typeof value !== 'string' || !value.isWellFormed()) {
    throw new TypeError(`${label} must be a valid Unicode string`);
  }
  const length = Buffer.byteLength(value, 'utf8');
  const min = allowEmpty ? 0 : 1;
  if (length < min || length > maxKvKeyBytes) {
    throw new RangeError(`Invalid ${label} length`);
  }
}

function kvPutManyOperation(entries) {
  if (!Array.isArray(entries)) throw new TypeError('KV entries must be an array');
  const count = entries.length;
  if (count < 1 || count > 64) throw new RangeError('Expected 1–64 KV entries');
  const seen = new Set();
  const wireEntries = [];
  let totalValueBytes = 0;
  for (let index = 0; index < count; index += 1) {
    const entry = entries[index];
    if (!Array.isArray(entry)) throw new TypeError('Each KV entry must be a [key, value] pair');
    if (entry.length !== 2) throw new RangeError('Each KV entry must contain a key and value');
    const key = entry[0];
    const value = entry[1];
    validateKvUtf8(key, { allowEmpty: false, label: 'KV key' });
    if (seen.has(key)) throw new RangeError('Duplicate KV key');
    seen.add(key);
    if (!(value instanceof Uint8Array)) throw new TypeError('KV value must be bytes');
    totalValueBytes += value.byteLength;
    if (totalValueBytes > MAX_FRAME_BYTES / 2) {
      throw new RangeError('EMDA-DB request exceeds the frame limit');
    }
    wireEntries.push({ key, value_hex: Buffer.from(value).toString('hex') });
  }
  return { op: 'kv_put_many', entries: wireEntries };
}

function validateKvKeysQuery(prefix, after, limit) {
  validateKvUtf8(prefix, { allowEmpty: true, label: 'KV prefix' });
  const prefixBytes = Buffer.from(prefix, 'utf8');
  let afterBytes = null;
  if (after !== null) {
    validateKvUtf8(after, { allowEmpty: false, label: 'KV after key' });
    afterBytes = Buffer.from(after, 'utf8');
    if (!after.startsWith(prefix)) {
      throw new RangeError('KV after key must start with prefix');
    }
  }
  if (!Number.isInteger(limit) || limit < 1 || limit > maxKvKeysLimit) {
    throw new RangeError('KV keys limit must be an integer between 1 and 128');
  }
  return {
    operation: { op: 'kv_keys', prefix, after, limit },
    prefixBytes,
    afterBytes,
    limit,
  };
}

function validateKvKeysResult(result, { prefixBytes, afterBytes, limit }) {
  if (result === null || typeof result !== 'object' || Array.isArray(result)) {
    throw new ResponseUnknownError('Invalid EMDA-DB KV keys response');
  }
  const fields = Object.keys(result);
  if (fields.length !== 2 || !Object.hasOwn(result, 'keys') || !Object.hasOwn(result, 'next_after')) {
    throw new ResponseUnknownError('Invalid EMDA-DB KV keys response');
  }
  const { keys, next_after: nextAfter } = result;
  if (!Array.isArray(keys) || keys.length > limit) {
    throw new ResponseUnknownError('Invalid EMDA-DB KV keys response');
  }
  const validated = [];
  let previous = afterBytes;
  for (let index = 0; index < keys.length; index += 1) {
    const key = keys[index];
    if (typeof key !== 'string' || !key.isWellFormed()) {
      throw new ResponseUnknownError('Invalid EMDA-DB KV keys response');
    }
    const keyBytes = Buffer.from(key, 'utf8');
    if (keyBytes.length < 1 || keyBytes.length > maxKvKeyBytes
        || keyBytes.length < prefixBytes.length
        || !keyBytes.subarray(0, prefixBytes.length).equals(prefixBytes)) {
      throw new ResponseUnknownError('Invalid EMDA-DB KV keys response');
    }
    if (previous !== null && Buffer.compare(keyBytes, previous) <= 0) {
      throw new ResponseUnknownError('Invalid EMDA-DB KV keys response');
    }
    previous = keyBytes;
    validated.push(key);
  }
  if (nextAfter !== null) {
    if (typeof nextAfter !== 'string' || validated.length === 0
        || nextAfter !== validated[validated.length - 1]) {
      throw new ResponseUnknownError('Invalid EMDA-DB KV keys response');
    }
  }
  return { keys: validated, next_after: nextAfter };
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
    return this.admit(await shard[requestBefore](operation, undefined, this.deadline));
  }

  admit(result) {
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
    const { concurrency = 1 } = limits ?? {};
    if (!Number.isInteger(concurrency) || concurrency < 1 || concurrency > 4) {
      throw new RangeError('Expected SQL read concurrency between 1 and 4');
    }
    const results = [];
    for (let start = 0; start < this.#shards.length; start += concurrency) {
      // Bound speculative work. Drain this batch before admitting any later partitions.
      const batch = this.#shards.slice(start, start + concurrency);
      const replies = await Promise.allSettled(batch.map(
        (shard) => shard[requestBefore](operation, undefined, budget.deadline),
      ));
      for (const reply of replies) {
        if (reply.status === 'rejected') throw reply.reason;
        const result = budget.admit(reply.value);
        if (!Array.isArray(result?.columns)
            || (results.length && JSON.stringify(result.columns) !== JSON.stringify(results[0].columns))) {
          throw new ResponseUnknownError('Invalid or inconsistent partition query columns');
        }
        results.push(result);
      }
    }
    return results;
  }
}
