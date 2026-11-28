# EMDA-DB language clients

Rust, Node.js and Python use the same [version 1 service
protocol](../docs/SELF_HOSTED_SERVER.md#tls-and-request-protocol). Each client
opens one authenticated TLS connection per operation and supports project
status, binary KV, JSON documents and parameterized SQL. They require TLS 1.3
with X25519MLKEM768 and AES-256-GCM.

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
