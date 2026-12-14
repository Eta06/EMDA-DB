# EMDA-DB Python SDK

Python client for the EMDA-DB version 1 service protocol over TLS 1.3
(`X25519MLKEM768` + `TLS_AES_256_GCM_SHA384`). See also [../README.md](../README.md).

## Checking the server certificate against a revocation list

Pass `check_server_crl=True` to `Client` and point `ca_file` at a PEM
bundle containing the trusted CA certificates and the issuing CA's
current signed certificate revocation list (CRL). The default is
`False` for deployments without a CRL. The option applies to the
server leaf on both single requests and new sessions through Python's
[`VERIFY_CRL_CHECK_LEAF`](https://docs.python.org/3/library/ssl.html#ssl.VERIFY_CRL_CHECK_LEAF).
Provision a complete CRL for the leaf issuer. Missing or expired lists
fail the handshake.

For a chain with an intermediate CA, pass `check_server_crl_chain=True`
to check the leaf and its issuer using
[`VERIFY_CRL_CHECK_CHAIN`](https://docs.python.org/3/library/ssl.html#ssl.VERIFY_CRL_CHECK_CHAIN).
This works independently of the leaf flag and takes precedence if both
are true. Both options default to false. For a root → intermediate → leaf
path, put the trusted root certificate, the root's CRL covering the
intermediate and the intermediate's CRL covering the leaf in `ca_file`.
The server presents the leaf and intermediate. Do not add an intermediate
as a trust anchor to work around a missing CRL. The SDK does not fetch
lists. Test the complete staged bundle before deployment.

Replace the bundle atomically after each update and before the list
expires. Recreate every client and close existing sessions. Single
requests reuse the trust context loaded at client creation, while
`open_session()` reads the file again. An earlier, still-valid list can
continue to accept a newly revoked certificate. Keep the bundle under
operator control and prevent rollback to earlier copies.

## Reading multiple KV values

On an unsharded `Client` or `Session`, `kv_get_many(keys)` reads a list or tuple
of 1–64 nonempty keys in one request. Each key can contain up to 1,023 UTF-8
bytes. The result preserves order and duplicates, with `bytes` for each hit
and `None` for a missing key. Empty values stay empty. All returned values together
must fit within 127 KiB (130,048 bytes), counting duplicates.

## Writing multiple KV values

On an unsharded `Client` or `Session` (never on `ShardedKv`), `kv_put_many(entries)`
atomically writes an ordered list or tuple of 1–64 `(key, value)` pairs in one request.
Each key must be a unique nonempty UTF-8 string of 1–1,023 bytes, and each
value must be `bytes` or `bytearray` (empty values are allowed). The full
encoded request must fit within the 256 KiB frame limit. Returns `None` on a
JSON `null` acknowledgement and never retries or falls back to single puts. A
malformed acknowledgement raises `ResponseUnknownError` and closes the session.

Upgrade ingress and workers together. All keys require write permission.
Reconcile the whole batch after an uncertain result. Splitting it into
individual writes would lose atomicity.

For bulk imports with entries already available, [compare groups of 16 and
64](../../benchmarks/results/2026-12-14-atomic-width/) against your latency
budget. The Python lab saw higher throughput and longer median request
times with 64 entries. Hex encoding doubles the value bytes before keys
and JSON overhead. Even 64 values of exactly 2 KiB exceed the frame limit.

## Listing KV keys (`kv_keys`)

`Client.kv_keys(prefix="", after=None, limit=64)` and
`Session.kv_keys(prefix="", after=None, limit=64)` list live KV keys matching
`prefix` in ascending unsigned UTF-8 byte order. `kv_keys` is only available on
ordinary `Client` and `Session` instances (never on `ShardedKv`).

- `prefix`: UTF-8 string of 0–1,023 bytes (empty string lists all live KV keys).
- `after`: `None` or a non-empty UTF-8 key of 1–1,023 bytes starting with
  `prefix` (exclusive lower bound).
- `limit`: integer in `1..128` (default `64`).
- Result: `{"keys": [...], "next_after": str | None}`, where `next_after`
  equals the page's last key only when more matching keys remain, and `None`
  when no more keys remain.

### Pagination example

```python
import os
from emda_db import Client

db = Client(
    host="127.0.0.1",
    port=7443,
    server_name="localhost",
    ca_file="ca.pem",
    project="app",
    credential="reader",
    token=os.environ["EMDA_TOKEN"],
)

after = None
while True:
    page = db.kv_keys(prefix="users/", after=after, limit=64)
    for key in page["keys"]:
        print(key)
    after = page["next_after"]
    if after is None:
        break
```

Or reuse one sequential connection with a session:

```python
with db.open_session() as session:
    after = None
    while True:
        page = session.kv_keys(prefix="users/", after=after, limit=64)
        for key in page["keys"]:
            print(key)
        after = page["next_after"]
        if after is None:
            break
```

### Semantics and failure handling

- **No cross-page snapshot**: Each page reads live keys at the time of that
  request. Keys inserted, updated, or deleted concurrently may appear or
  disappear between pages (for example, a key inserted before `after` is not
  visited on subsequent pages, while a key inserted after `after` may be
  returned on a later page).
- **No retries**: The client sends each `kv_keys` request at most once and
  never retries automatically on `ConnectError`, `ServerError`, or
  `ResponseUnknownError`.
- **Strict response validation**: Responses that violate the envelope shape,
  `prefix`/`after` bounds, `limit`, unsigned UTF-8 byte order, or `next_after`
  invariant raise `ResponseUnknownError` (and retire the active `Session`).

## Running offline KV tests

```sh
python3.15 -m unittest -v test_kv_keys.py test_kv_put_many.py
```

## Conditional edits (0.8 development)

On unsharded projects use `kv_compare_put(key, expected, value)` and
`kv_compare_delete(key, expected)` on a client or session. Pass the bytes from the
original read. Only a put accepts `None` for a missing key. The SDK
sends a SHA-256 digest of existing bytes. The server checks and writes
atomically. Identical bytes still match after a change and reversal.
On `conflict`, read again and reconcile. Never fall back to an unconditional
write or automatically retry an ambiguous result.

### Write acknowledgements

KV puts and deletes (including `kv_put_many` and conditional edits) and document
creates, inserts and replacements require a JSON null result. Document deletion
returns a boolean. A malformed success raises `ResponseUnknownError`
and closes the session. The write may have committed. Read the current
state before deciding what to do next. These checks apply to the typed
methods. Callers of raw `request` validate the operation result themselves.

### Idle sessions and missing replies

The server waits up to one second between requests, or less if its
configured request timeout is shorter. Open a fresh session after a pause.
An existing session does not reconnect or replay a write. A connection
closed while idle can surface as `ResponseUnknownError` when the next
write attempts to use it. Losing the reply to a committed write can
produce the same error.

Use a new connection to read the affected keys before deciding what to
do. Account for other writers when interpreting the result. A current
value alone cannot identify which request wrote it. The
[session loss tests](test_kv_session_loss.py) exercise both outcomes
with an isolated writer, including readback after a server restart.
