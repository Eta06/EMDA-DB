# EMDA-DB Python SDK

Python client for the EMDA-DB version 1 service protocol over TLS 1.3
(`X25519MLKEM768` + `TLS_AES_256_GCM_SHA384`). See also [../README.md](../README.md).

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

## Running offline `kv_keys` tests

```sh
python3.15 -m unittest -v test_kv_keys.py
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

KV puts and deletes (including conditional edits) and document creates,
inserts and replacements require a JSON null result. Document deletion
returns a boolean. A malformed success raises `ResponseUnknownError`
and closes the session. The write may have committed. Read the current
state before deciding what to do next. These checks apply to the typed
methods. Callers of raw `request` validate the operation result themselves.
