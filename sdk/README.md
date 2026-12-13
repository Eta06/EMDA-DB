# EMDA-DB language clients

Rust, Node.js and Python use the same [version 1 service
protocol](../docs/SELF_HOSTED_SERVER.md#tls-and-request-protocol). Each client
uses one authenticated TLS connection per operation by default and supports project
status, binary KV, JSON documents and parameterized SQL. They require TLS 1.3
with X25519MLKEM768 and AES-256-GCM.

## Bounding concurrent economy SQL calls

Share a concurrency limit across all writers targeting the same project.
For example, use a bounded work queue with four workers, each owning one
session and awaiting each response before starting another statement.
Leave room for maintenance and other clients under both the connection
and project limits. Apply a deadline to time spent in the client queue
as well as the network call. Reject excess work locally before sending
it if the queue is full.

In a [30-writer reclaim test](../benchmarks/results/2026-12-13-queue-bursts),
four concurrent calls and 250 ms each for server admission and reclaim
allowed all 960 inserts to finish. A wave of 30 took up to 267 ms.
Measure your own tail latency and refusal rate. The
[server counters](../deploy/harbor/README.md#economy-admission) distinguish
project saturation, a full SQL queue and expired waits. Longer waits
cannot create more slots. Never automatically replay a write after a
lost response or an unknown outcome.

## Single-project KV operations

| Action | Rust operation | Python method | Node.js method |
|---|---|---|---|
| List keys | `KvKeys` | `kv_keys` | `kvKeys` |
| Create if absent or replace matching bytes | `KvComparePut` | `kv_compare_put` | `kvComparePut` |
| Delete matching bytes | `KvCompareDelete` | `kv_compare_delete` | `kvCompareDelete` |

Pass the previous value as bytes in Python and Node.js. For create only,
use `None` or `null` respectively. Rust callers supply the digest or
`"missing"` as described in the [wire contract](../docs/SELF_HOSTED_SERVER.md#conditional-kv-edits).
These operations are available on ordinary and economy projects outside
fixed KV shards. A page cursor is exclusive and does not pin a snapshot.
Deploy compatible workers and ingress before using new operations. A
`conflict` leaves the key intact. A missing reply requires reconciliation.

## Partitioned Document and SQL projects

Pass 2–256 authenticated worker clients in fixed partition order to
`PartitionedProject` in Rust, Python or Node.js. Provision the same
collection and table schemas on every partition before routing application
data. Each worker applies its own credential policy.

- Document get, insert, replace and delete route by the UTF-8 collection
  and document ID. The shared placement hashes a two-byte big-endian
  length followed by the bytes of each field, then uses the first
  eight SHA-256 bytes modulo the partition count. Multi-ID reads accept
  at most 128 IDs and preserve input order.
- SQL callers supply an application partition key for single-worker
  statements. Use one consistent key for all rows that must share a
  local transaction. The key uses the same UTF-8 hash as fixed KV routing.
- Read-only SQL fan-out returns one local result per partition in
  partition order. The server rejects mutations on this path even with
  an admin token. Each read is a local snapshot and column lists must
  match. Global ordering and aggregation belong to the caller.

Multi-partition reads use one cumulative deadline and response byte cap.
A failed partition, mismatched query shape or exhausted budget fails the
whole request. The Python SQL client can have up to four partition reads
in flight per call and admits their results in partition order.
Node defaults to sequential SQL reads. Its [concurrency option](node/README.md#read-several-sql-partitions-concurrently)
allows batches of up to four reads per call.
Keep the partition order stable and explicitly migrate
data before changing the partition count.

The macOS and Raspberry Pi 5 drill used separate worker projects over
hybrid TLS. The client routed both Document records, returned the SQL
rows in partition order, and rejected a SQL mutation on the read path.
Disconnecting the Pi link caused the combined read to fail while the
Mac partition remained readable.

```python
from emda_db import PartitionedProject

db = PartitionedProject([worker_0, worker_1])
db.document_insert("people", "İpek", {"name": "İpek"})
db.sql_on("tenant-123", "INSERT INTO readings VALUES (?, ?)", [1, 42])
rows_by_partition = db.sql_read_all("SELECT reading FROM readings", timeout=5)
```

## Node.js

Use Node.js 24.15 or newer with a TLS provider that supports X25519MLKEM768.
Install this package from the checkout with `npm install /path/to/EMDA-DB/sdk/node`.
Connect to an existing server using the trusted CA file and a project credential.

```js
import { readFileSync } from 'node:fs';
import { Client } from 'emda-db-client';

const db = new Client({
  host: '127.0.0.1',
  port: 7443,
  serverName: 'localhost',
  ca: readFileSync('ca.pem'),
  project: 'app',
  credential: 'worker',
  token: process.env.EMDA_TOKEN,
});

await db.kvPut('workers/current', Buffer.from('ready'));
const status = await db.kvGet('workers/current');
const result = await db.sql('SELECT name FROM users WHERE id = ?', [123n]);
```

Pass SQL integers outside JavaScript's safe integer range as `bigint`.
Integers outside the safe range are returned as `bigint` when the response encodes
them as integer literals. KV reads return a `Buffer` or `null`.

For repeated operations on a standalone server, open a negotiated session.

```js
const session = await db.openSession();
try {
  await session.kvPut('workers/current', Buffer.from('ready'));
  const status = await session.kvGet('workers/current');
} finally {
  session.close();
}
```

Await each operation before sending the next. The server closes a session
after at most one second of inactivity and allows up to 8,192 exchanges.
The client closes the session after a lost response. Reconcile writes that
raised `ResponseUnknownError` before trying them again.

## Python

Use Python 3.15 or newer with OpenSSL support for X25519MLKEM768. Install the
package from the checkout with `pip install /path/to/EMDA-DB/sdk/python`.

```python
import os
from emda_db import Client

db = Client(
    host="127.0.0.1",
    port=7443,
    server_name="localhost",
    ca_file="ca.pem",
    project="app",
    credential="worker",
    token=os.environ["EMDA_TOKEN"],
)

db.kv_put("workers/current", b"ready")
status = db.kv_get("workers/current")
result = db.sql("SELECT name FROM users WHERE id = ?", [123])
```

The Python client accepts an IP address for `host` and verifies the
certificate against `server_name`. KV reads return `bytes` or `None`.

To reuse one authenticated connection to a standalone server, open a session.
The session exposes the same operation methods as the client.

```python
with db.open_session() as session:
    session.kv_put("workers/current", b"ready")
    status = session.kv_get("workers/current")
```

Sessions send one request at a time. The server closes an idle session
after at most one second and caps it at 8,192 exchanges. An unsupported
session handshake raises `ConnectError` before transmission. After a
lost response, `ResponseUnknownError` retires the session. Reconcile
an ambiguous write before sending it again.

## Sharded KV

Provision a [fixed KV layout](../docs/SELF_HOSTED_SERVER.md#fixed-layout-kv-shards)
and construct one authenticated `Client` per shard. Pass the clients in
zero-based shard-index order. Node.js and Python expose `ShardedKv` with
the same KV methods and result types as `Client`:

```python
from emda_db import ShardedKv

db = ShardedKv("events-v1", [shard0, shard1])
db.kv_put("workers/current", b"ready")
```

Rust exposes `remote::ShardedKv::new(layout, clients)` and accepts KV
operations with `request()`. All three SDKs compute the same owner from
the UTF-8 key and send the same layout field.

## Failure handling and version checks

The clients surface a connection error before transmission, a server error
with its original code, or an unknown response after transmission begins.
Reconcile mutations after an unknown response or server `outcome_unknown`.
The SDKs issue each request once.

The integration tests connect to the same built Rust server with hybrid TLS
required. Changes to the wire contract should update all clients and their
integration tests in the same change.

```sh
cargo build --locked --features server --bin emda-server
(cd sdk/node && npm test)
(cd sdk/python && python3.15 -m unittest -v)
```

## Conditional KV writes and upgrade order

Upgrade workers and every Harbor ingress before deploying clients that
require conditional writes. Either component at v0.7.0 rejects these
operations with `invalid_request`. Never turn that refusal into an
unconditional update. Current Rust, Python and Node sessions close on
`invalid_request` or `unsupported_version` and return the original code.
Open a fresh session for later work. No SDK resends the request.
An expectation checks the current bytes. A change followed by an exact
restoration of the old bytes cannot be distinguished from no change.

| Intent | Python | Node | Rust operation |
|---|---|---|---|
| Insert if absent | `kv_compare_put(k, None, data)` | `kvComparePut(k, null, data)` | `KvComparePut` with `expected_sha256: "missing"` |
| Replace matching bytes | `kv_compare_put(k, old, data)` | `kvComparePut(k, old, data)` | `KvComparePut` with SHA-256 of old bytes |
| Remove matching bytes | `kv_compare_delete(k, old)` | `kvCompareDelete(k, old)` | `KvCompareDelete` with SHA-256 of old bytes |

Use lowercase hexadecimal for the Rust digest and payload. Hash the
original bytes, including zero-length values. A missing key and a stored
empty value have different meanings. On `conflict`, read again before
deciding whether to propose a new mutation. If the response is lost
after transmission, reconcile state before further writes. The sharded
KV wrapper does not support these operations.

See the [SDK upgrade exercise](../docs/UPGRADE_DRILL.md#sdk-pairings).
