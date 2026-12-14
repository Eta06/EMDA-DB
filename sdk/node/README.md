# EMDA-DB Node.js SDK

Node.js client for the EMDA-DB version 1 service protocol over TLS 1.3
(`X25519MLKEM768` + `TLS_AES_256_GCM_SHA384`). See also [../README.md](../README.md).

## Checking server certificate revocation

Set `serverCrl` on the client alongside `ca` to supply a signed PEM
revocation list. Pass a string or Buffer per list, or a nonempty array
for several issuers. Use one PEM list per element. For example, add
`serverCrl: readFileSync('issuer.crl')` to the client below. Omit the
option if no CRL policy is in use. Explicit `undefined`, null and empty
entries are invalid.

The SDK passes these lists to [Node TLS](https://nodejs.org/api/tls.html#tlscreatesecurecontextoptions)
when it constructs the shared context for requests and sessions.
Provision current lists for your issuer chain and test your chain before
deployment. The [direct connection tests](../../benchmarks/results/2026-12-13-tls-identity/README.md#node-server-certificate-revocation)
use a root that signs the server leaf directly. For a root → intermediate →
leaf chain, supply the root as `ca` and set
`serverCrl: [readFileSync('intermediate-signed.pem'), readFileSync('root-signed.pem')]`.
The [three-level tests](../../benchmarks/results/2026-12-14-sdk-chain-crl/)
exercise both lists on direct and Harbor ingress connections.

The SDK does not download or refresh lists. Distribute updates through
a trusted channel, recreate clients and close existing sessions on
each change. A still-valid list from before a revocation can continue
to accept that certificate.

## Reading multiple KV values

On an unsharded `Client` or `Session`, `kvGetMany(keys)` reads an array
of 1–64 nonempty keys in one request. Each key can contain up to 1,023 UTF-8
bytes. The result preserves order and duplicates, with a `Buffer` for each hit
and `null` for a missing key. Empty values stay empty. All returned values together
must fit within 127 KiB (130,048 bytes), counting duplicates.

## Writing multiple KV values

On an unsharded `Client` or `Session` (never on `ShardedKv`), `kvPutMany(entries)`
atomically writes an ordered array of 1–64 `[key, value]` pairs in one request. Each key
must be a unique nonempty well-formed UTF-8 string of 1–1,023 bytes, and each
value must be a `Uint8Array` or `Buffer` (empty values are allowed). The full
encoded request must fit within the 256 KiB frame limit. Resolves to `null` on a
JSON `null` acknowledgement and never retries or falls back to single puts. A
malformed acknowledgement rejects with `ResponseUnknownError` and closes the
session.

Upgrade ingress and workers together. All keys require write permission.
Reconcile the whole batch after an uncertain result. Splitting it into
individual writes would lose atomicity.

For bulk imports with entries already available, [compare groups of 16 and
64](../../benchmarks/results/2026-12-14-atomic-width/) against your latency
budget. The Python lab saw higher throughput and longer median request
times with 64 entries. Hex encoding doubles the value bytes before keys
and JSON overhead. Even 64 values of exactly 2 KiB exceed the frame limit.

## Listing KV keys (`kvKeys`)

`client.kvKeys(prefix = '', after = null, limit = 64)` and
`session.kvKeys(prefix = '', after = null, limit = 64)` list live KV keys
matching `prefix` in ascending unsigned UTF-8 byte order. `kvKeys` is only
available on ordinary `Client` and `Session` instances (never on `ShardedKv`).

- `prefix`: well-formed UTF-8 string of 0–1,023 bytes (empty string lists all
  live KV keys).
- `after`: `null` or a non-empty well-formed UTF-8 key of 1–1,023 bytes
  starting with `prefix` (exclusive lower bound).
- `limit`: integer in `1..128` (default `64`).
- Result: `{ keys: string[], next_after: string | null }`, where `next_after`
  equals the page's last key only when more matching keys remain, and `null`
  when no more keys remain.

### Pagination example

```js
import { readFileSync } from 'node:fs';
import { Client } from 'emda-db-client';

const db = new Client({
  host: '127.0.0.1',
  port: 7443,
  serverName: 'localhost',
  ca: readFileSync('ca.pem'),
  project: 'app',
  credential: 'reader',
  token: process.env.EMDA_TOKEN,
});

let after = null;
do {
  const page = await db.kvKeys('users/', after, 64);
  for (const key of page.keys) {
    console.log(key);
  }
  after = page.next_after;
} while (after !== null);
```

Or reuse one sequential connection with a session:

```js
const session = await db.openSession();
try {
  let after = null;
  do {
    const page = await session.kvKeys('users/', after, 64);
    for (const key of page.keys) {
      console.log(key);
    }
    after = page.next_after;
  } while (after !== null);
} finally {
  session.close();
}
```

### Semantics and failure handling

- **No cross-page snapshot**: Each page reads live keys at the time of that
  request. Keys inserted, updated, or deleted concurrently may appear or
  disappear between pages (for example, a key inserted before `after` is not
  visited on subsequent pages, while a key inserted after `after` may be
  returned on a later page).
- **No retries**: The client sends each `kvKeys` request at most once and
  never retries automatically on `ConnectError`, `ServerError`, or
  `ResponseUnknownError`.
- **Strict response validation**: Responses that violate the envelope shape,
  `prefix`/`after` bounds, `limit`, unsigned UTF-8 byte order, or `next_after`
  invariant reject with `ResponseUnknownError` (and retire the active
  `Session`).

## Running offline KV tests

```sh
node --test test_kv_keys.mjs test_kv_put_many.mjs
```

## Conditional edits (0.8 development)

On unsharded projects use `kvComparePut(key, expected, value)` and
`kvCompareDelete(key, expected)` on a client or session. Pass the bytes from the
original read. Only a put accepts `null` for a missing key. The SDK
sends a SHA-256 digest of existing bytes. The server checks and writes
atomically. Identical bytes still match after a change and reversal.
On `conflict`, read again and reconcile. Never fall back to an unconditional
write or automatically retry an ambiguous result.

### Write acknowledgements

KV puts and deletes (including `kvPutMany` and conditional edits) and document
creates, inserts and replacements require a JSON null result. Document deletion
returns a boolean. A malformed success raises `ResponseUnknownError`
and closes the session. The write may have committed. Read the current
state before deciding what to do next. These checks apply to the typed
methods. Callers of raw `request` validate the operation result themselves.

## Read several SQL partitions concurrently

Pass clients in stable partition order. Each client must address a distinct project.

```js
import { PartitionedProject } from 'emda-db-client';

const db = new PartitionedProject(clients);
const results = await db.sqlReadAll('SELECT id FROM items WHERE id >= ?', [1], {
  concurrency: 4, timeoutMs: 3000, maxResponseBytes: 1048576,
});
```

The default is one request at a time. Set an integer from 1 to 4 to control
the maximum simultaneous TLS connections per call. Larger batches can wake
several workers at once. Each partition reads its own snapshot. The client
waits for the whole batch, then checks results in partition order under one
deadline and one aggregate UTF-8 JSON byte cap. The cap applies to returned
results. In-flight replies can use additional memory. If a partition fails,
columns disagree or a limit is exceeded, the call rejects without partial
results, retries or further batches. Writes and document reads are unchanged.
