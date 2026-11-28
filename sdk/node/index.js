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
    const { host, port, serverName, project, credential, token, timeoutMs } = this.#options;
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

      const timer = setTimeout(() => transportFailure(new Error('Deadline expired')), timeoutMs);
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
    if (!Array.isArray(params) || params.length > 256) throw new RangeError('Invalid SQL parameter list');
    return this.request({ op: 'sql', statement, params: params.map(encodeSqlValue) });
  }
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
    if (typeof key !== 'string' || !key.isWellFormed()) {
      throw new TypeError('KV key must be a valid Unicode string');
    }
    const encoded = Buffer.from(key, 'utf8');
    if (encoded.length < 1 || encoded.length > 1023) {
      throw new RangeError('Invalid KV key length');
    }
    const prefix = createHash('sha256').update(encoded).digest().readBigUInt64BE();
    return this.#shards[Number(prefix % BigInt(this.#shards.length))];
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
