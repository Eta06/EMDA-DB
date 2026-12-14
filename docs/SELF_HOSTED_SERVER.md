# Self-hosted EMDA-DB server

The experimental `emda-server` binary serves key-value, JSON document and SQL
operations over TLS 1.3. It uses the same witnessed storage engine as the
embedded Rust API. The server is opt-in at build time. macOS and Linux are
supported by the engine.

```sh
cargo build --release --locked --features server --bin emda-server
install -d -m 700 ./emda-data
./target/release/emda-server ./server.json
```

Run the server as an unprivileged account. Its provisioning paths and their
parents must be controlled by the operator. Use a PEM certificate chain valid
for the server DNS name and a matching PEM key. Store the private key where only
the service account and trusted administrators can read it. The server prints
`READY address:port` after checking project storage paths, opening always-on
projects and binding successfully.

Generate a separate random 32-byte secret for each credential. Give the client
the 64-character lowercase hexadecimal encoding of the secret and store the
SHA-256 digest of the **raw 32 bytes** as lowercase hex in the server config.
Choose an explicit Unix expiry time. Put credentials in the server
configuration or use a separate live credentials file.

```json
{
  "bind": "127.0.0.1:7443",
  "data_root": "./emda-data",
  "tls_cert": "./server-cert.pem",
  "tls_key": "./server-key.pem",
  "require_hybrid_kex": true,
  "timeout_ms": 5000,
  "max_connections": 32,
  "max_concurrent_wakes": 2,
  "max_queued_wakes": 0,
  "max_total_wake_weight": 2,
  "projects": [
    {
      "id": "example",
      "max_in_flight": 4,
      "request_rate": {"requests_per_second": 100, "burst": 20},
      "idle_timeout_ms": 30000,
      "data_log_bytes": 4000000000,
      "sql_log_bytes": 1000000000,
      "max_live_keys_per_store": 16384,
      "credentials": [
        {
          "id": "deploy",
          "token_sha256": "<64 lowercase hex digits>",
          "expires_unix_seconds": 1900000000,
          "role": "admin"
        }
      ]
    }
  ]
}
```

Paths are relative to the current process directory when given as relative
paths. Project and credential IDs accept 1–48 lowercase ASCII letters, digits
and hyphens. A secret digest may be used only once in a server configuration.
Each configured project has separate `data/` and `sql/` stores, owned by the
server account and under private directories.

## Scoped API credentials

Each credential has its own identity, role and expiry. Omit `scope` for
access to all datasets in the project at the specified role. Use a scope for
applications and automation that only need particular keys or collections.

```json
{
  "id": "public-site",
  "token_sha256": "<64 lowercase hex digits>",
  "expires_unix_seconds": 1900000000,
  "role": "write",
  "scope": {
    "kv_prefixes": {"public/": "read", "ingest/": "write_only", "ingest/audit/": "read"},
    "document_collections": {"catalog": "read", "events": "write"},
    "sql_tables": {"products": "read", "measurements": "write"},
    "sql_row_filters": {"products": {"column": "visibility", "equals": "public"}}
  }
}
```

An explicit scope must be an object. The maps inside it default to empty.
Prefixes match original
UTF-8 key bytes, and the longest matching prefix sets the KV permission.
Collection names match exactly. A `write` grant includes reading, and
`write_only` permits ordinary mutations and denies read requests.
Both conditional KV operations require read and write access, including
insert-if-missing. A `write_only` prefix cannot use them. Mutation results
can still reveal whether a key or document existed. The key's role caps every grant, so a `read` key cannot write. Scoped keys can operate
on rows within allowed datasets. A direct SQL join requires read permission on
every input table. A scoped standalone SELECT can enforce one exact text
equality per table before aggregation, ordering and limits. NULL and unmatched
rows are excluded. Set `"allow_writes": true` on a row filter and grant
the table `write` or `write_only` to permit scoped mutations. The filter
column must be part of the primary key and every unique index. An INSERT
checks every effective row before writing. UPDATE and DELETE apply the
same filter as reads, and UPDATE preserves the filter column. Filtered
table inputs in joins, CTEs, subqueries, schema changes and writes to
tables with foreign-key relationships
require project-wide credentials. Creating collections also requires a
project-wide key.

### Live credential updates

Set `credentials_file` in `server.json` to enable live updates and remove the
inline `credentials` arrays from the project entries. The file lists every
configured project exactly once. It uses the same credential fields and scopes
as the inline form. Use an empty array for a project with no active keys.

```json
{
  "projects": [
    {
      "id": "example",
      "credentials": [
        {
          "id": "public-site",
          "token_sha256": "<64 lowercase hex digits>",
          "expires_unix_seconds": 1900000000,
          "role": "read"
        }
      ]
    }
  ]
}
```

Write the complete replacement file beside the current one, atomically
rename it into place, and send `SIGHUP` to the server. Under systemd use
`systemctl reload emda-server@example.service`. Check the service log for
the validation result. The command signals the process and can return before
validation finishes. A malformed file, wrong project set or duplicate digest
rejects the entire reload and leaves the current policy active. Restore the
valid file before a restart, which loads the file from disk.

Each successful update takes effect for subsequent authentication. Requests
which already authenticated can finish under their original grants. To rotate
without interrupting clients, publish a new credential ID and digest, migrate
clients, then remove the old credential in a second update. Removing an ID
revokes it for subsequent requests. The server's reload log records success or
failure without token material. Harbor can use the host-local key API below
for delegated issuance and revocation.

### Operator key commands

With a live credentials file configured, use the local operator CLI to list,
issue, rotate and revoke keys. Initialize the policy with one entry per
configured project. Each entry can start with an empty `credentials` array.

```sh
emda-server keys ./server.json list example
emda-server keys ./server.json issue example site-reader read 1900000000 ./scope.json
emda-server keys ./server.json rotate example site-reader 1900000001
emda-server keys ./server.json revoke example site-reader
```

`scope.json` is the optional scope object shown above. Rotation retains the
key's role and scope. Issue and rotate print the new token once on stdout.
The policy stores its digest. Listing shows ID, role, expiry and scope.
Commands serialize concurrent operators, validate the replacement, preserve
owner, group and permission bits, and sync the policy and directory. Use an
operator-owned directory and regular policy file with write access limited
to the operator. Coordinate any direct file edits with the CLI.

Reload after preparing a change. On hosts where the systemd service sees the
file through a private mount, use the host path when invoking the CLI.

```sh
sudo emda-server keys /etc/emda/projects/example/server.json \
  --policy-file /etc/emda/projects/example/live/credentials.json \
  revoke example site-reader
sudo systemctl reload emda-server@example.service
```

### Delegated key management API

Run the key authority as a separate host-local process. Use an operator-owned
policy file, an operator-owned accounts file and a private directory for the
Unix socket. The data service can keep its read-only policy mount. Pass the
host policy path to the authority.

```sh
emda-server key-api ./server.json ./accounts.json ./credentials.json ./private/keys.sock
```

An accounts file contains a separate set of identities and grants.

```json
{
  "accounts": [
    {
      "id": "project-automation",
      "token_sha256": "<management token digest>",
      "expires_unix_seconds": 1900000000,
      "projects": {"example": "manage_read"}
    }
  ]
}
```

Generate management tokens independently of data tokens. An account can
receive `list`, `manage_read` or `manage_write` for each configured project.
Managers can issue, rotate or revoke keys at or below their granted role.
A managed key cannot outlive the account that issues or rotates it.
Project-wide administrative data keys stay under operator control.
Publish account changes atomically. The authority reads the current
account policy at each request.

Each connection exchanges one four-byte big-endian length and its UTF-8
JSON body in each direction. Requests are limited to 64 KiB and responses
to 1 MiB. The request has `account`, `token`, `project` and an
`operation` object. The operation has an `op` field with one of:

| Operation | Fields |
| --- | --- |
| `list` | none |
| `issue` | `id`, `role`, `expires_unix_seconds` and optional `scope` |
| `rotate` | `id`, `expires_unix_seconds` |
| `revoke` | `id` |

Success returns `{"ok":true,"result":...}`. Issue and rotate return the
new token in `result.token`. Listing returns metadata only. A failed
publication can return `outcome_unknown`; check the policy before retrying.
Removing a management account prevents new management requests. Revoke any
data keys that should be disabled through the key policy.

Set `credentials_poll_ms` to an interval from 100 to 60,000 milliseconds
to let the data service detect atomic policy replacements without a signal.
Otherwise apply published changes with the existing operator reload.
The private Unix socket provides host-local access. The TLS listener below
provides remote access for trusted management clients.

### Provisioning management accounts

Initialize the operator-owned accounts file with `{"accounts":[]}` and
write a grants file such as `{"example":"manage_read"}`. Use the operator
commands to manage project accounts.

```sh
emda-server key-accounts ./server.json ./accounts.json issue automation 1900000000 ./grants.json
emda-server key-accounts ./server.json ./accounts.json list
emda-server key-accounts ./server.json ./accounts.json rotate automation 1900000001
emda-server key-accounts ./server.json ./accounts.json revoke automation
```

Issue and rotate print the new token once. List prints grant metadata.
Commands validate project names and replace the file durably. The authority
reads account changes on subsequent requests without a restart.

For a configured federation, use the same operator CLI to provision its
subject grants. The JSON file contains `sub`, `client_id`,
`expires_unix_seconds` and a `projects` map. Reapplying a grant replaces
the projects and expiry for that subject and client pair.

```sh
emda-server key-accounts ./server.json ./accounts.json federated-list
emda-server key-accounts ./server.json ./accounts.json federated-grant ./subject.json
emda-server key-accounts ./server.json ./accounts.json federated-revoke service-subject harbor-client
```

### Remote key gateway

Use `key-api-tls` with the same authority files and a separate listener
configuration. The process uses the same project grants and durable policy
format as the Unix socket authority.

```sh
emda-server key-api-tls ./server.json ./accounts.json ./credentials.json ./gateway.json
```

```json
{
  "bind": "127.0.0.1:7444",
  "tls_cert": "management-cert.pem",
  "tls_key": "management-key.pem",
  "client_ca": "management-client-ca.pem",
  "max_connections": 8,
  "timeout_ms": 5000
}
```

TLS paths are relative to `gateway.json`. Clients need a certificate signed
by the configured client CA and a management token or enabled federated
access token. They must
also verify the gateway's certificate and hostname. The gateway requires
TLS 1.3 with `X25519MLKEM768` and AES-256-GCM. It disables early data and
session resumption. Keep the client CA scoped to management callers.

Connections beyond the configured ceiling are closed before request
processing. The deadline starts when the server accepts a connection.
A filesystem operation already in progress can outlive it. SIGINT and
SIGTERM close the listener and let admitted requests drain. Keep the
authority off the data plane's service port.

#### Management client certificate revocation

Follow the [CRL publication procedure](CRL_OPERATIONS.md) to validate
and replace a list, reload the gateway and confirm both a revoked client
and an unaffected client behave as expected.

For a dedicated CA that signs client leaves directly, set
`"client_crl": "management-clients.der"` in `gateway.json`. The path is
relative to the gateway configuration. Supply one full, signed DER X.509
certificate revocation list with a current `nextUpdate`. The issuer must
permit CRL signing. Omitting both CRL settings leaves revocation checks off.

For clients signed by one intermediate, trust only the root in `client_ca`.
Set `client_crl` to the intermediate's list of client certificates and
`client_issuer_crl` to the root's list covering the intermediate. Supply
both files with distinct issuer names. The issuer list alone prevents
startup. A leaf list alone leaves the intermediate's status unknown.
Use separate gateways when rotation requires more than two lists.
See the [two-list rollout](CRL_OPERATIONS.md#management-clients-with-an-intermediate).

A missing, empty, malformed or non-regular file, a file larger than 1 MiB,
or an explicit JSON null prevents startup. The verifier checks the signed
list against the client chain on each new handshake. A revoked serial,
unknown revocation status, invalid signature or expired list blocks
authentication. Test a valid client and a revoked client after rollout.
A ready listener alone cannot confirm that the issuer matches.

#### Reloading management TLS material

The `key-api-tls` process reads its server certificate, private key,
client CA and optional client CRLs at startup and again on SIGHUP. Keep
these paths private and use regular files. The gateway keeps the paths
from startup. Changing paths, enabling or disabling CRL checking, or
changing listener settings in `gateway.json` requires a restart.

1. Stage matching files and [check the server chain](#live-listener-certificate-rotation)
   with each required trust bundle. Validate the management client CA
   separately. Publish each file
   by atomic rename and finish all replacements before signaling. Serialize
   deployments so files cannot change during reload.
2. Send `kill -HUP "$gateway_pid"` to the management process. Check stderr
   for `key API TLS configuration reloaded`. A file read or parse failure
   or mismatched key logs `key API TLS reload failed` and retains the entire
   prior configuration. A failed update leaves a newly revoked certificate
   usable under the previous list. Restrict access until the update succeeds.
3. Verify the served leaf and repeat positive and negative client probes.
   A successful reload confirms construction of the TLS configuration.
   Issuer, signature and expiry checks on the CRL happen during handshakes.

[Gateway rotation tests](../benchmarks/results/2026-12-13-point-frame/identity/README.md)
verified that new connections use the replacement configuration. A
connection admitted before retirement could still submit its one request
after reload. A missing server intermediate also allowed reload but
prevented new clients from authenticating the gateway. Revoke compromised
management tokens separately. Reload before CRL expiry and after each
revocation. The gateway does not fetch updates or track the highest CRL
number. Protect the files against rollback to an older still-valid list.

#### Federated management tokens

The TLS gateway accepts short-lived RS256 JWT access tokens issued for its
configured audience. Add an optional `federation` object to `accounts.json`.
The Unix gateway continues to use local account credentials.

```json
{
  "accounts": [],
  "federation": {
    "issuer": "https://identity.example",
    "audience": "emda-key-management",
    "max_token_lifetime_seconds": 600,
    "jwks": {
      "keys": [
        {"kid": "idp-2026-01", "kty": "RSA", "alg": "RS256", "use": "sig", "n": "<base64url RSA modulus>", "e": "AQAB"}
      ]
    },
    "subjects": [
      {"sub": "automation-123", "client_id": "harbor", "expires_unix_seconds": 1900000000, "projects": {"app": "manage_read"}}
    ]
  }
}
```

Use the provider's public signing keys with the fields shown above. Publish
replacements of the accounts file atomically to rotate keys or revoke grants.
The gateway reads this file for each request. Omit `account` in the key API
request and pass the JWT as `token`. The gateway validates the signature,
`at+jwt` type, issuer, audience, expiry, issuance time, token ID, optional
not-before time, and the local subject plus client binding. Newly issued data
keys expire by the earlier of the token and grant deadlines. Removing a
management grant takes effect for new requests. Revoke previously issued data
keys separately if needed. Provider discovery and login are operated externally.
[JWT access token profile](https://www.rfc-editor.org/rfc/rfc9068.html)

## Language clients

The Rust, Node.js and Python clients use the same versioned protocol for KV,
documents and SQL. The [Node.js and Python SDK guide](../sdk/README.md) shows
how to use them and run the integration tests.

An open project can keep two parsed `sql_read` statements sharing a
512-byte SQL text budget. Only successful executions count toward reuse.
Denied requests and execution errors do not protect a cached statement
from eviction. If both entries were inserted or successfully reused since
the last reset, the next successful cacheable miss clears both reference
flags and keeps both entries. A later successful miss can evict an entry
that has not been reused since the reset. The byte limit can require
dropping the other entry too.
Parameter values and query results are never part of this cache.
Repeated `sql_read` requests for a single table can reuse a bound plan
while the project SQL store is open. The server checks authorization and
deadlines on each request and reads the current catalog inside the
transaction. Credentials with SQL row filters use a request-local plan.

### Packed SQL reads

Build the server with `--features server,packed-sql` to use a prepared
projection for one numeric SQL table in a project. The projection
contains plaintext. Use a supported ordinary store and keep the
independent 32-byte key in an operator-owned file with permissions
`0600`. Projects with a native `store_key_file` reject this option.
Deploy binaries that recognize `packed_sql` before adding the field
to a shared configuration during a rolling upgrade.

Prepare the projection while the project SQL store is offline.

```sh
emda-server prepare-packed-sql /srv/emda/projects/app/sql events /etc/emda/app-packed.key
```

Add the table and absolute key path to the project's server configuration.

```json
"packed_sql": {"table":"events","key_file":"/etc/emda/app-packed.key"}
```

The command publishes `packed.scan` inside the SQL directory. On startup
or project wake, the server authenticates the file and verifies its source
against the canonical log. It checks the wake deadline between reads.
Missing, unusable or unauthenticated artifacts leave the canonical
query path available. A block damaged after activation fails the
affected read.

Repeated single-table `sql_read` requests can use the projection when
their transaction snapshot matches it. After a commit, an eligible
request can verify the appended log records and apply their changes
in memory. The accepted suffix is at most 1 MiB and 4,096 log operations,
with at most 1,024 changed rows in the overlay. A request that needs a
refresh uses canonical rows if another refresh is in progress, if the
schema changed, or if the refresh would exceed its bounds. Row-filtered
requests also use canonical rows.

Timed requests use the existing artifact for refreshes. The artifact
is derived data and can be prepared independently after restoring a
backup. When a read detects too many changed rows or logged operations,
it queues a rebuild for the background maintenance worker and uses
canonical rows. The worker builds from a stable, witnessed snapshot
and publishes the derived file atomically. Before attaching it, the
worker verifies that snapshot's log prefix and applies the bounded
tail of later commits. A conflict or a busy publication lock leaves
the work eligible for retry.

The first queued rebuild wakes the worker immediately. After a
retryable conflict, the worker starts with a 5 ms delay and doubles
it on consecutive retry passes, up to 250 ms. It checks for other
pending work every 250 ms. It can hold an open store until a rebuild
finishes, then releases it to the idle reaper.
Sleeping projects stay closed until an authorized request wakes them.
On wake, an existing stale artifact can queue a rebuild. Shutdown
joins the maintenance worker before releasing the stores.

## Rust client

Enable the `remote-client` feature and use `database_engine::remote::Client`.
Provide a trusted CA bundle and the server name from its certificate. The
client verifies the certificate and requires hybrid TLS with the same
parameters as the default server. It supports KV, documents and parameterized
SQL. It preserves signed 64-bit SQL integers and performs no automatic retries.
Use the SDK error category to distinguish a connection failure before sending
a request from an uncertain response after sending began.

```rust
use database_engine::SqlValue;
use database_engine::remote::{Client, ClientOptions, Operation};
use std::time::Duration;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let client = Client::with_ca_pem(
        ClientOptions {
            address: "127.0.0.1:7443".parse()?,
            server_name: "localhost".into(),
            project: "example".into(),
            credential: "deploy".into(),
            token: std::env::var("EMDA_API_TOKEN")?,
            timeout: Duration::from_secs(5),
        },
        "ca.pem",
    )?;
    let rows = client.request(&Operation::sql(
        "SELECT name FROM users WHERE id = ?",
        &[SqlValue::Integer(1)],
    )?)?;
    println!("{rows}");
    Ok(())
}
```

### Rust server certificate revocation

Use `Client::with_ca_pem_and_server_crl(options, "roots.pem", std::fs::read("issuer.der")?)`
with a current PEM issuer bundle and one full DER-encoded certificate
revocation list (CRL) from the server leaf issuer. This constructor disables
session resumption and checks the leaf on each new TLS connection. It rejects
unknown status and expired lists. It checks the leaf only.

For a root → intermediate → server path, use the chain constructor.

```rust
let client = Client::with_ca_pem_and_server_chain_crls(
    options,
    "roots.pem",
    std::fs::read("intermediate-signed.der")?,
    std::fs::read("root-signed.der")?,
)?;
```

The intermediate signs the list covering server leaves. The root signs
the list covering the intermediate. Provide two complete DER lists with
distinct issuer names, each at most 1 MiB. Keep the root in the trust
bundle and serve the leaf and intermediate together. Every new connection
checks the dates of the trust bundle and the revocation status of all
non-anchor certificates on the verified path. This does not require a
specific path length. Unknown status or expired lists fail the handshake.
Test a real request before switching traffic. Constructing a client alone
cannot verify that the lists cover the presented path.

`Client::with_ca_pem` checks issuer dates without a CRL. Low-level
`Client::new` and `Client::with_server_crl` accept a prebuilt
`rustls::RootCertStore` that lacks certificate dates. Callers must enforce
anchor lifetimes themselves on those paths.

Supply trusted updates before expiry and after every revocation. Rebuild
clients and close existing sessions when replacing either list. A still-valid
older list can continue to accept a newly revoked leaf. The SDK does not
download updates or prevent rollback to an earlier list.

## TLS and request protocol

The default requires the `X25519MLKEM768` group and
`TLS_AES_256_GCM_SHA384`. Clients unable to negotiate both are rejected.
Setting `require_hybrid_kex` to `false` allows TLS 1.3 classical groups for
compatibility. Hybrid key agreement remains preferred in compatibility mode.
TLS early data and session resumption are disabled. Clients must verify the
server certificate and DNS name. This policy protects key establishment for
observed sessions using hybrid exchange. Certificate authentication, stored
data and backups require their own protection. See the [isolation threat
model](PROJECT_ISOLATION.md#cryptography-and-data-protection).

For workloads with many short connections, use an ECDSA P-256 server
certificate if your certificate authority and clients support it. The
[certificate benchmark](../benchmarks/results/2026-11-29-tls-certificate-cpu/README.md)
measured less server signing work with P-256. Keep hybrid key agreement
enabled. RSA and named-curve ECDSA certificates are both supported.

Generate a named-curve private key and certificate request for your DNS name.

```sh
umask 077
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 \
  -pkeyopt ec_param_enc:named_curve -nodes -subj /CN=db.example.test \
  -addext subjectAltName=DNS:db.example.test \
  -keyout server-key.pem -out server.csr
```

Use the issued PEM chain as `tls_cert` and the matching key as `tls_key`.
Named-curve encoding lets the server match the certificate and private key
at startup. Some certificate tools emit explicit curve parameters by default.

### Live listener certificate rotation

The data server and Harbor ingress read the PEM chain and private key from
regular files. SIGHUP reloads the pair from the original paths even without
a credentials file. Policy reload runs first and has an independent result.
Automatic credential polling only updates policy. Keep the listener paths
protected against writes by the service account and untrusted users.

Check every configured CA before deployment and regularly during service.
Rust PEM clients, Harbor worker routes and the management gateway's
`client_ca` require **every** certificate in the trust file to be current
when loading it and when verifying a new peer. The window opens at the
latest `notBefore` and closes at the earliest `notAfter` (UTC). Even one
unused, expired or future CA blocks the entire bundle. Keep clocks accurate.
Use dedicated bundles and remove the retiring CA before that deadline.
Restart ingress for worker trust changes, reload management client trust and
rebuild Rust clients. A rejected management reload retains the previous
context and its original deadline. Close existing sessions separately.
Probe fresh connections with both retained and retired identities.

The following example checks every CA in certificate-only PEM files with a
one-day renewal margin. It requires OpenSSL and checks dates and CA basic
constraints only. A valid path through one root can hide an expired second
root during a handshake.

```sh
python3.15 -B scripts/check_trust_dates.py --min-validity-seconds 86400 \
  clients/overlap.pem clients/new-root.pem management/client-ca.pem
```

Stage and validate the new pair before replacing either file. From the
source checkout, use Python 3.15 with hybrid TLS support to test the
staged identity in memory. Repeat `--ca` for each independent trust bundle
that must accept the new identity. Test each required hostname separately.

```sh
python3.15 -B scripts/check_listener_tls.py --hostname db.example.org \
  --chain staged/chain.pem --key staged/key.pem \
  --ca clients/overlap.pem --ca clients/new-root.pem
```

Require exit zero before publishing the exact files checked. Keep the
previous pair available for rollback. This checks the name, key and chain
against the supplied roots with OpenSSL. For each bundle, the listener
must present the selected path in order, starting with its leaf. Only
the final trust anchor may be omitted. A client bundle containing a
missing intermediate can otherwise make an incomplete chain appear valid.
Remove duplicate or unrelated certificates. If a cross-signed chain leads
to a different verified path, this conservative check also rejects it.
It also checks the dates of every
CA loaded into each client context, including unused overlap roots.
It prints success only after all bundles pass. Keep the separate PEM
check above for file contents, CA constraints and the renewal margin.

For revocation checks, supply current PEM CRLs from each issuer on the
verification path, including the root that signed the intermediate.

```sh
python3.15 -B scripts/check_listener_tls.py --hostname db.example.org \
  --chain staged/chain.pem --key staged/key.pem \
  --ca clients/overlap.pem --ca clients/new-root.pem \
  --crl staged/root.crl.pem --crl staged/intermediate.crl.pem
```

Each CRL file must contain only X509 CRL PEM blocks. With any `--crl`,
OpenSSL checks the full selected chain for every client bundle. A missing
required list, expired required list or revoked intermediate or leaf
blocks publication under this procedure. Without `--crl`, revocation
is unchecked. Use [CRL operations](CRL_OPERATIONS.md) separately to
control rollback and distribution.

This offline check does not change runtime verification or test
Rust server support or deployed clients. The listener can load a matching
leaf and key even when a missing or incorrect intermediate prevents all
fresh clients from connecting. A reload log alone cannot confirm service.

Serialize publication with all SIGHUP senders, including policy deployment. Signal
the listener once both files are visible. Look for
`listener TLS configuration reloaded` or `listener TLS reload failed`.
A read, parse or key mismatch failure keeps the previous identity. Repair
the files before restarting. After success, verify the expected certificate
fingerprint, issuer, name and validity from a fresh client connection.
Existing sessions retain the identity used at handshake. Drain and restart
to retire those sessions or change paths, key exchange policy or worker CA
settings. Credential checks still apply to each request.

The supplied systemd worker units use `LoadCredential=` for TLS. They see
startup copies, so restart those units after changing the source PEM files.
A successful reload of unchanged copies does not prove certificate rotation.

For planned rotation to a new trust anchor, distribute the combined trust
bundle to clients first. Check that they can still read through the old
endpoint. Rotate the pair as above. Reconnect and verify
the expected name, hybrid group and cipher with the new trust bundle.
Remove the old anchor after all endpoints have moved and verify a client
trusting only the old anchor can no longer connect. Renewing a leaf under
the same CA does not invalidate the old leaf. Handle compromise separately
through the issuer's revocation and incident response procedures.

By default each TLS connection accepts one request and emits at most one
response. Encode both as a four-byte unsigned big-endian length followed by that many UTF-8 JSON
bytes. Both bodies are bounded at 256 KiB. The request contains `version: 1`,
`project`, `credential`, `token` and an `operation` object with an `op` field.
A response is `{"ok":true,"result":...}` or `{"ok":false,"error":"..."}`.

A successful `kv_get` can return at most 131,060 raw bytes after accounting
for the JSON envelope and hex encoding. Both profiles return `limit` for
larger values (for example, from an embedded writer) before reading the
log payload. Such a refusal does not verify the payload checksum.

The standalone server and Harbor ingress (0.7+) support sequential sessions negotiated
with TLS ALPN `emda-session-v1`. Wait for each response before sending the
next request. Every frame carries its own credentials and undergoes the
same authorization, admission, and durability checks. A session uses
one global connection slot until close and permits up to 8,192 exchanges.
Between frames it closes after one second of inactivity, or sooner if
the configured request timeout is shorter. The request timeout for
subsequent frames starts at the first byte. A malformed or unsupported
request ends the session after its error response. Harbor ingress authenticates each frame against the current
credential policy and resolves its route independently, with a five-second
frame-read ceiling. The client session does not pin an upstream worker
connection or reserve a project slot between requests. Single-request
clients continue to close after one reply.

The Rust SDK exposes `Client::open_session()`, Python exposes
`Client.open_session()` as a context manager, and Node.js exposes
`await client.openSession()`. Session negotiation failure sends no requests.
A lost response retires the session and callers should reconcile any
ambiguous write before retrying.

| Operation | Fields in addition to `op` | Minimum role |
| --- | --- | --- |
| `project_ping` | none | any authenticated credential |
| `project_status` | none | project-wide `admin` |
| `project_wake` | none | project-wide `admin` |
| `project_usage` | none | project-wide `admin` |
| `economy_reclaim` | `grant_bytes` (unsigned integer within the configured allowance) | project-wide `admin`, economy only |
| `kv_get` | `key` | `read` |
| `kv_get_many` | `keys` | `read` for every key |
| `kv_keys` | `prefix`, optional `after`, `limit` | `read` for the entire prefix |
| `kv_put` | `key`, lowercase `value_hex` | `write` |
| `kv_put_many` | `entries` containing `key` and lowercase `value_hex` | `write` for every key |
| `kv_compare_put` | `key`, `expected_sha256`, lowercase `value_hex` | `write` |
| `kv_compare_delete` | `key`, `expected_sha256` | `write` |
| `kv_delete` | `key` | `write` |
| `document_create` | `collection`, `schema` with a `fields` array | `admin` |
| `document_get` | `collection`, `id` | `read` |
| `document_insert`, `document_replace` | `collection`, `id`, `document` | `write` |
| `document_delete` | `collection`, `id` | `write` |
| `sql_read` | `statement`, optional `params` | `read`, rejects mutations even for admins |
| `sql` | `statement`, optional `params` | `read` for queries and EXPLAIN, `write` for DML, `admin` for DDL |

KV keys are 1–1,023 UTF-8 bytes. Missing KV keys and document IDs in existing
collections return `null`. A found KV value is lowercase hex. Document
deletion returns a boolean. SQL parameters and row cells are JSON scalars.
Clients must use a JSON decoder that preserves signed 64-bit integers exactly.
SQL result objects contain either `columns` and `rows`, or a `status` and,
for DML, an affected `rows` count. Each SQL request runs in one bounded
transaction. DDL requiring online maintenance is outside this protocol.

Malformed messages, unsupported versions, authentication, authorization,
limits, engine errors and commit ambiguity have distinct response codes.
Project existence and invalid credentials share `unauthorized`. Responses
exclude SQL text, storage paths, token data and engine diagnostics. Before
commit expiry returns `timeout` if a response can be sent. If a write response
is lost or reports `outcome_unknown`, reconcile with a read or application
operation ID before repeating the write.

### Conditional KV edits

On an unsharded project, `kv_compare_put` accepts `"missing"` for
`expected_sha256` to create an absent key. For replacement or
`kv_compare_delete`, send the lowercase SHA-256 hex digest of the
previous raw value bytes. Empty bytes have a digest and count as present.
The comparison reads the full stored value, even for a missing-key
expectation. It hashes and checksums the log payload in chunks of at most
64 KiB, so a digest can match an embedded value larger than a GET reply.
Both operations require permission to read and write the key. In particular
a scoped `write_only` grant cannot test existence or a guessed value.

Success returns JSON `null`. A stale expectation returns `conflict` and
leaves the key unchanged. Re-read before deciding whether to submit a
different edit. Matching bytes do not prove the value was unchanged in
between. If another writer restores the old bytes, the comparison succeeds.

On either profile, a successful `kv_get` overlapping one conditional
edit can return the complete value from before or after the edit. An
absent key returns JSON `null`, while an empty value returns `""`.
A read started after the writer receives success sees the edit on that
same project and server if no other write intervenes. This also applies
when the reader reuses a TLS session opened before the write. Separate
requests do not share a snapshot. The [concurrent SDK test](../sdk/python/test_conditional_kv.py)
checks replacement, deletion and recreation with two readers.

### Reading known KV keys together

On an unsharded ordinary or economy project, send
`{"op":"kv_get_many","keys":["a","missing","a"]}`. With one byte
`ff` stored at `a`, the result is `["ff",null,"ff"]`. Empty values are
`""`. The server captures one index state for the entire array. It
checks the most specific prefix grant for every key before opening
storage. An unreadable key rejects the entire request with `forbidden`.

Supply 1–64 keys of 1–1,023 UTF-8 bytes each. The serialized request
must fit the 256 KiB frame. Values together may occupy up to 127 KiB
before hex encoding, counting duplicate results. Larger results return
`limit` without a partial array. Splitting a request gives each part
its own read state. Fixed shards and Harbor KV groups are unsupported.
Upgrade the server and ingress before using this operation. Older
versions may reject it with `invalid_request` and close the session.

### Writing KV pairs atomically

Use one `kv_put_many` when all inserts or replacements belong to one commit.
For example, this operation stores two binary values, the second empty.

```json
{"op":"kv_put_many","entries":[{"key":"app/a","value_hex":"00ff"},{"key":"app/b","value_hex":""}]}
```

Supply 1–64 distinct keys, each 1–1,023 UTF-8 bytes. The entire serialized
request, including credentials and hex expansion, must fit 256 KiB.
Ingress and worker each require write access to every key. A write-only
prefix is sufficient. A forbidden key or invalid value rejects the whole
batch. The operation overwrites without comparing prior values. Use
`kv_get_many` for a consistent read of the group within its response limit.

A successful reply has a single null result after synchronization. A lost
reply or `outcome_unknown` leaves the entire commit uncertain. Reconcile
before taking further action. Concurrent writers may already have changed
the keys. Splitting a batch loses atomicity. Upgrade both ingress and
worker first. Older releases can reject the operation with `invalid_request`
and retire the session. Fixed shards and Harbor KV groups are unsupported.

Rust and Python expose `kv_put_many` on clients and sessions. Node exposes
`kvPutMany`. Each accepts ordered pairs of keys and byte values.

### Browsing KV keys

On an unsharded ordinary or economy project, send
`{"op":"kv_keys","prefix":"orders/","after":null,"limit":64}`.
The result contains `keys` in UTF-8 byte order and `next_after`. Continue
with the same prefix and the returned cursor until it is null. The cursor
is exclusive and must be a valid key starting with the prefix. A key equal
to the prefix is included on the first page. An empty prefix selects all KV
keys. The limit is 1–128. A page can end early to fit the response frame,
especially when key names contain characters that need JSON escaping.

Each request reads the current index. Updates between pages can change
later results. Inserts at or before the cursor will not be seen. No values
or document keys are returned. A scoped credential must have read access
to the whole requested range, including all more specific rules. Request a
narrower readable prefix if a child is write-only. Fixed-layout shards
reject this operation.

## Fixed-layout KV shards

Each shard is a separate project store with its own authentication,
capacity limits, backup and placement. Provision one writable route for
each shard index and use the same layout identifier and shard count on
all projects in the logical KV database. Use a new identifier for a
different layout. Add `kv_shard` to each project's server config:

```json
"kv_shard": {"layout": "events-v1", "index": 0, "count": 2}
```

Supported layouts have 2–256 shards with zero-based indices. Compute
the owner from the first eight bytes of SHA-256 of the UTF-8 key,
interpreted as an unsigned big-endian integer modulo the shard count.
Put the layout identifier in the top-level `kv_layout` request field
for each KV operation. The server checks both the identifier and the
key's owner before opening a transaction. A missing or incorrect
identifier or wrong owner yields `wrong_shard`. Admins can inspect the
configured layout in `project_status` without waking a project.

New layouts require empty project stores. The server records the layout
in the data log before serving requests and checks it on reopen or wake.
Backups that include that record preserve the layout binding. Each shard
reserves one live-key slot for the record. Shard projects accept only
KV and project status operations.

The Rust, Node.js and Python SDKs provide `ShardedKv` for a client per
shard in index order. An unavailable shard affects its own keys and
never triggers a retry on a different shard. Durability and atomicity
apply to the individual shard. Online rebalancing, cross-shard
transactions and distributed document or SQL queries remain open.

### Prepare a replacement KV layout offline

Disable writes and stop the old shard workers before redistribution.
Keep the old routes quiesced until every new shard is ready and clients
switch to the new layout identifier. List every source shard once in the
operator plan. The order of the source entries is arbitrary.

```json
{
  "sources": [
    {"project_dir": "/srv/events/shard-000", "store_key_file": "/etc/emda/events-old.key"},
    {"project_dir": "/srv/events/shard-001", "store_key_file": "/etc/emda/events-old.key"}
  ],
  "options": {
    "source_layout": "events-v1",
    "destination_layout": "events-v2",
    "destination_shards": 3,
    "max_log_bytes_per_shard": 536870912,
    "max_live_keys_per_shard": 100000,
    "max_live_key_bytes_per_shard": 8388608
  },
  "destination_store_key_file": "/etc/emda/events-new.key"
}
```

The optional `max_live_key_bytes_per_shard` defaults to 8 MiB (1–67,108,864
bytes). It applies to each store opened during redistribution, including
encrypted stores. Use the same limit across preparation and cutover and
match the serving projects' `max_live_key_bytes_per_store`. Account for
encoded key prefixes, layout metadata and historical peaks during replay.
Deleting keys does not remove those peaks from the log. Older operators
require the default limit and omission of the new field.

```sh
emda-server kv-reshard /etc/emda/events-reshard.json /srv/events-v2
```

The command holds the source store locks, verifies the complete old
layout and recomputes ownership for each live key. The resource caps
apply to each source and destination store. Plaintext sources can omit
their key files. Any encrypted source requires an encrypted destination.

The command reopens and verifies every staged shard before publishing
the destination in one operation without overwriting an existing path.
Use the resulting `shard-000`, `shard-001`, and subsequent directories
as project directories with the new layout, their matching indices
and the destination store key. If publication reports an uncertain
directory sync, inspect the destination before retrying. Source
ownership and acknowledged contents remain available for an operator
rollback before the first new-layout write.

### Prepare a KV layout from live-source checkpoints

Use one retained checkpoint per source shard to assemble a replacement
layout while the old workers keep serving. Each checkpoint directory
contains `manifest`, `data.emda` and `sql.emda`. Pin the checkpoint
directories against retention cleanup for the duration of the job. The
plan uses the same `options` object as the offline command. Provide a
destination store key, a verification budget per restored store, and
replace the `sources` entries with checkpoint directories and archive
keys:

```json
{
  "sources": [
    {"checkpoint_directory": "/srv/checkpoints/shard-000/01795905600000000000", "archive_key_file": "/etc/emda/archive-000.key"},
    {"checkpoint_directory": "/srv/checkpoints/shard-001/01795905602000000000", "archive_key_file": "/etc/emda/archive-001.key"}
  ],
  "options": {
    "source_layout": "events-v1",
    "destination_layout": "events-v2",
    "destination_shards": 3,
    "max_log_bytes_per_shard": 536870912,
    "max_live_keys_per_shard": 100000,
    "max_live_key_bytes_per_shard": 8388608
  },
  "destination_store_key_file": "/etc/emda/events-new.key",
  "max_scan_bytes_per_store": 4294967296
}
```

```sh
emda-server kv-reshard-checkpoints /etc/emda/events-checkpoints.json /srv/events-v2-base
```

The restore verifies both archives against each shard's authenticated
boundaries, even when the archives contain writes newer than the
checkpoint. Private temporary stores and the final shards are encrypted
with the destination key. Budget space for both sets of stores.
`reshard-checkpoints.json` is published with the verified shards and
records the data and SQL offsets and SHA-256 of the authenticated
manifest for each source index. The proof also seals the exact contents
of every replacement store with the destination key. Keep the original
manifests for catch-up. Regenerate an older version 1 base with
`kv-reshard-checkpoints` to obtain a sealed version 2 proof.

### Catch up a checkpoint-based KV layout

Retain a newer checkpoint for each source while the old workers
serve. A source without a newer checkpoint can repeat its current
checkpoint. Add `base_layout_directory` pointing at the last prepared
generation. Use the same `options`, `destination_store_key_file` and
`max_scan_bytes_per_store` fields as the base plan. Each `sources`
entry identifies an original shard and its two checkpoint directories:

```json
{
  "index": 0,
  "base_checkpoint_directory": "/srv/checkpoints/shard-000/01795905600000000000",
  "checkpoint_directory": "/srv/checkpoints/shard-000/01795905630000000000",
  "archive_key_file": "/etc/emda/archive-000.key"
}
```

```sh
emda-server kv-reshard-catch-up /etc/emda/events-advance.json /srv/events-v2-next
```

The command checks the sealed base and verifies both checkpoint hashes
against the same authenticated archive history. It replays KV puts and
deletes through the newer boundary, including mutations encoded in
source batches. It rejects placement changes and SQL log advances.
The original generation stays available for retry. The catch-up job
copies its live values into a new private generation before applying
the suffix. Budget space for both generations.

The server rejects checkpoint-based generations while cutover is pending.
Keep ingress on the old layout and preserve the cutover marker on each
replacement shard.

### Freeze a source KV shard for its final checkpoint

On a single-project KV worker, enable `"allow_kv_freeze": true` in
the private replication configuration. Set `max_file_bytes` to at
least 2048 and `max_scan_bytes` large enough to verify both source
logs. Enable this only where access to the replication socket is
controlled by operators authorized to stop writes. Fetch-only
identities should use a forced command restricted to
`replication-fetch`.

Choose one nonzero random 32-byte ID for the migration and reuse it
for every source shard and retry. Save each receipt on the control
host:

```sh
emda-server replication-freeze /srv/emda/events/replication/export.sock \
  "$transition_id_hex" > shard-000.freeze.json
```

The worker waits for admitted KV mutations, captures the paired data and
SQL checkpoint, and durably records the transition and checkpoint digest
before returning a receipt. It continues serving KV reads and replication.
New KV puts and deletes return `write_frozen`. The freeze persists on
restart, including a restart with the control command disabled.

The receipt includes the checkpoint bytes and an archive-key
authenticated binding to the project, layout, shard index and transition.
Use its checkpoint with the existing follower archives for the final
catch-up. Keep the archive key and source logs stable until the migration
finishes. Retry a lost response with the same ID. The worker rejects a
different ID or a changed checkpoint.

The freeze covers workers that understand the marker. Disable older
binaries, out-of-band writers and independently writable copies through
the ownership authority. Use the retirement and activation procedure
below to publish the new layout after the final catch-up.

### Activate a caught-up KV layout

Use this procedure when the operator can exclusively open the sole
authoritative store directories for the complete old layout. Drain old
ingress and old workers, stop automatic restarts and prevent alternate
copies from becoming writable. Capture final checkpoints after writes
have drained. For a stopped worker, use
[encrypted-project-backup](#back-up-and-restore-an-entire-project) with that
shard's existing archive key to produce the final manifest and both
archives. Run catch-up through those final points and keep the old
workers stopped throughout activation and any retries.

The activation plan uses the same `options` and
`destination_store_key_file` as the catch-up plan. Set
`prepared_layout_directory` to the sealed final generation. Each
`sources` entry identifies one stopped source shard:

```json
{
  "index": 0,
  "project_dir": "/srv/events/shard-000",
  "store_key_file": "/etc/emda/events-old.key",
  "archive_key_file": "/etc/emda/archive-000.key"
}
```

Omit `store_key_file` for an unencrypted source. Reserve room for one
small retirement record in every source log. The operator also needs
disk space for a private copy of the sealed layout.

```sh
emda-server kv-reshard-cutover /etc/emda/events-cutover.json /srv/events-v2
```

The command verifies exact final log lengths and authenticated history
under all source locks, including the SQL logs. It records a durable
retirement witness in each original data log before atomically
publishing the replacement. The original worker configuration
cannot reopen a retired shard. Start the new workers and switch
ingress and clients to the new layout only after the command succeeds.

If the command is interrupted, retain the original generation, plan
and destination path. Retry with that same plan and path. A retry
recognizes retirement records already written and a matching published
receipt. Old data remains on disk for recovery. Restoring an old
backup as a writer requires a separate recovery decision under the same
ownership authority. Hosts using independent writable replicas still
require a distributed storage fence before this procedure can be used.

### Activate a KV layout whose source stores are on separate hosts

Freeze each source with the same transition ID, catch up the replacement
to all final checkpoints, and retain the freeze receipts. The source
hosts must each hold the sole authoritative copy for their shard. Drain
and stop the older workers before taking their exclusive store locks.
Use the storage authority to fence any independently writable copies.

On the destination host, write an activation plan with the same
`options` and `destination_store_key_file` as the catch-up plan.
Set `prepared_layout_directory` to the final sealed generation and
`transition_id` to the freeze ID shared by all sources. List each
source once with its expected project, archive key, freeze receipt and
the local path for its retirement receipt:

```json
{
  "index": 0,
  "project": "events-000",
  "archive_key_file": "/etc/emda/archive-000.key",
  "freeze_receipt_file": "/srv/migration/shard-000.freeze.json",
  "retirement_receipt_file": "/srv/migration/shard-000.retired.json"
}
```

```sh
emda-server kv-reshard-intent /etc/emda/events-activation.json /srv/events-v2
```

The intent command verifies the entire freeze receipt set against the
sealed replacement. Use the printed activation ID on every source.
On each source host,
write a retirement plan with `project`, `activation_id`,
`freeze_receipt_file`, the same `options`, and a `source` object with
`index`, `project_dir`, `archive_key_file` and the optional
`store_key_file`. Run the command on the host with the original
stores and securely copy its output to the corresponding
`retirement_receipt_file` on the destination host.

```sh
emda-server kv-reshard-retire /etc/emda/events-source-retirement.json
```

The source command checks the exact final log lengths and digests under
exclusive locks and durably records retirement before signing the
receipt. Once retired for one activation ID, a source rejects another
ID. Retry a lost response with the same plan.

```sh
emda-server kv-reshard-activate /etc/emda/events-activation.json /srv/events-v2
```

This verifies the entire receipt set and publishes the destination
atomically. Keep the prepared generation and its intent on the
original destination host through retries. After activation succeeds,
start the new workers and switch ingress and clients to the new layout.

The 2026-11-29 drill at `4c5b5a5c` moved a two-shard layout across
macOS/APFS and a Raspberry Pi 5 with Linux/ext4 on NVMe into three
encrypted macOS shards. Each source's encrypted follower applied an
authenticated data segment from byte 247 to 447. The SQL boundaries
remained unchanged. The destination staged the frozen checkpoints
from the archives and refused activation while the Pi retirement
receipt was missing. Both original worker configurations refused to
restart after retirement. A TLS client verified four final values,
two deleted keys and a new write that survived an activation retry.

### Switch Harbor ingress to an activated KV layout

Configure a stable public project ID under `kv_groups` in the
Harbor ingress configuration. Keep the active manifest and its lock
in a directory owned by the ingress process with mode 0700. The
active and candidate manifests are separate private files; write
candidates by atomic rename.

```json
{
  "id": "events",
  "active": "/var/lib/emda/ingress/events.active.json",
  "candidate": "/var/lib/emda/ingress/events.candidate.json"
}
```

The initial active manifest has `generation: 0`, the existing
`layout`, and `shards` in shard-index order. Each shard entry names
its existing Unix worker router and an unscoped admin probe credential:

```json
{
  "route": {
    "id": "shard-000",
    "socket": "/run/emda-routes/events-000/worker.sock",
    "server_name": "localhost",
    "ca_file": "/etc/emda/harbor/events-000.pem"
  },
  "probe_credential": "readiness",
  "probe_token_file": "/etc/emda/harbor/events-000-probe.key"
}
```

For [worker revocation checks](../deploy/harbor/README.md#worker-certificate-revocation),
supply `worker_crl` inside each `route` alongside `ca_file`. Add
`worker_issuer_crl` for intermediate revocation. All shards in one layout
must use the same mode (off, leaf, or chain). A live layout replacement
cannot remove or weaken an enabled check. Each candidate supplies its own
paths. Preserve the policy when restoring a manifest offline.

The token file contains the raw 32-byte probe credential and uses the
same private permissions as other server key files. Each separately
configured worker must accept the public project's application
credential, since ingress verifies and forwards the caller's credential.
Keep probe credentials out of the public credential policy.

After activating the replacement and starting its shard workers,
publish a candidate with the next `generation`, the new `layout`,
the current ID as `previous_layout`, and replacement `shards`.
Include `activation: {"directory": "/srv/events-v2", "id": "<hex-id>"}`
pointing to the private published layout directory and the activation ID.
Use a new layout ID for each migration.

Ingress confirms the activation receipt, checks each worker's
authenticated layout and index, and reads one key from each shard.
It publishes the complete route map as one durable update. Clients
using the stable project without a layout ID continue with the new
routes. Requests carrying the old ID return `wrong_shard`.
On restart ingress opens the last durable active manifest.

## Admission and storage limits

- The global connection cap covers unauthenticated handshakes and partial
  frames. Excess sockets close immediately. After authentication, a separate
  per-project in-flight cap returns `busy`. Requests have a deadline from
  acceptance and responses have a separate one-second write window.
  The server can reuse up to four idle connection handlers per process.
  A handler releases its connection slot before waiting for another socket
  and exits after 250 ms idle time or during shutdown.
- Optional `request_rate` adds an independent token bucket per project.
  Set `requests_per_second` and `burst` to integers from 1 to 100,000.
  The burst is available initially, then each admitted authenticated request
  consumes one token. An empty bucket returns `rate_limited` before storage
  access. Unauthenticated requests do not consume project tokens.
- `project_ping` confirms credentials with `{"authenticated":true}`. It
  uses project admission and rate limits. It does not request any dataset
  privileges, identify the role or wake project storage. Omit `kv_layout`.
  Ingress may start a stopped worker to handle the request.
- `project_status` reports the project's store state, current concurrency,
  configured rate and storage caps, and counters since process start. The
  `busy` counter records per-project concurrency rejections. Counters are
  sampled independently. Only a project-wide administrator can call it.
  It uses the global TLS connection limit and does not consume project
  tokens or wake the stores. The `idle_timeout_ms` field reports the
  configured inactivity interval or null on an always-on project.
- `project_wake` opens and immediately releases the project stores through
  normal project admission, rate limits and wake scheduling. Use an
  unscoped project admin and omit `kv_layout`. Success returns
  `{"storage":"open"}` and starts a fresh idle interval. A timeout can
  leave the stores open. No user data is requested or mutated. Calling
  `project_status` afterwards observes the current state without extending
  that interval. Python and Node expose `project_wake()` and `projectWake()`.
- `project_usage` samples disk usage and, for a dedicated worker, CPU and RAM.
  It requires a project-wide administrator and uses the project's admission
  and rate limits.
  It reads filesystem metadata without opening the stores or extending their
  idle deadline. A project can opt in to request CPU accounting.
  Harbor can start a stopped worker when it forwards a request.
  Query a running worker directly for per-shard usage.
- Engine deadlines are cooperative. I/O already in progress can outlive them.
  Each SQL statement is limited to 4,096 visited rows and 128 returned rows,
  among other bounds. A response exceeding the frame size returns `limit`.
- The two configured log caps apply at open and before appending, including
  concurrent write reservations. The sum bounds the encoded logs. Witnesses,
  lock files, filesystem allocation, backups and host storage are separate.
  Overwriting or deleting a value also appends a record. Reclamation and
  project-wide physical disk limits can use a dedicated Linux volume.
- Each ordinary data and SQL store independently enforces
  `max_live_keys_per_store` and `max_live_key_bytes_per_store` (default
  8388608 bytes, range 1–67108864). Economy projects reject the byte setting.
  A KV key uses its UTF-8 byte length plus one namespace byte. Collection,
  index and SQL keys also count in their respective stores. This is a limit
  on encoded key bytes, not process memory. Budget for index and allocator
  overhead before increasing it. Both plaintext and encrypted stores must
  fit the historical live set during replay. Lowering the cap after deletes
  can still prevent reopening. Before rolling back to a worker with the
  fixed 8 MiB cap, verify a disposable copy with that worker and omit the
  new field from its configuration.
  Admission counts writes already queued for that store in log order,
  including any earlier deletions. Independent requests can share a sync
  while both live-key caps apply.
  Ordinary transactions (including conditional KV edits, document writes
  and SQL mutations) reserve the store's entire index. One transaction
  can use up to the smaller of the project caps and 65,536 keys or 16 MiB
  of key bytes per store. Concurrent transactions share those totals.
  Exceeding the per-transaction cap returns `limit`. Contention for the
  aggregate budget can return `busy` or a SQL `limit`. Raising the project's
  key cap further does not increase the snapshot budget. For workloads
  needing transactions above these thresholds, partition before reaching
  the limit or evaluate the checkpoint-backed economy profile.
  Ordinary exact document reads fetch schema and data consistently
  without reserving the entire index. The [capped server benchmark](../benchmarks/results/2026-11-29-capped-server-scaling/README.md)
  measures the effect through 16 clients.
- Projects in one server process share a UID, address space and global
  connection pool. Provision independent processes and service accounts for
  OS-enforced access separation. See the [deployment
  boundaries](PROJECT_ISOLATION.md#deployment-boundaries).

## Reading disk usage

The Rust SDK accepts `Operation::ProjectUsage`. Python exposes
`client.project_usage()` and Node.js exposes `client.projectUsage()`.

The response contains `data` and `sql` objects. Each reports
`records_file_bytes` (the current length of `records.log`),
`records_allocated_bytes` (the filesystem's allocated blocks for that file in
bytes), and `log_limit_bytes` (the configured engine log limit). A store that
has never been initialized reports zero for both measured fields. The log's
length includes on-disk encoding overhead and can include an unacknowledged
tail. Concurrent writes can advance either log between samples.

For a dedicated Linux volume, `volume` reports `capacity_bytes`,
`used_bytes`, `available_bytes` for an unprivileged writer, and the configured
`limit_bytes`. The filesystem's reserved blocks can make used plus available
smaller than capacity. Otherwise, `volume` is null. The two log counters
cover only the log files. Use the dedicated volume figures to account for
other files and filesystem allocation within that volume. A missing
initialized log, invalid file, or changed project or store directory
identity returns `unavailable`.

### Dedicated-worker CPU and RAM

On Linux and macOS, a server in dedicated-worker mode (`--single-project` or
`--replication`) also reports a `worker` object. The `user_cpu_microseconds` and `system_cpu_microseconds`
counters cover all threads in that process since launch, including TLS and
background work. `resident_bytes` samples the current resident set and
`peak_resident_bytes` is the process high-water mark. Linux current RSS is
an OS estimate and is null if procfs is unavailable. Use deltas between CPU
samples to calculate usage over a window. CPU totals and peak RSS reset when
the worker process restarts. These counters describe the process. For total
cgroup memory, filesystem cache charges and quota enforcement, use the host's
cgroup counters.

Shared-process deployments return `worker: null` to keep the process counters
private from separate project administrators. The same value indicates that
worker metrics are unavailable on the platform or process sampling failed.

### Request CPU by project

On Linux and macOS, set `measure_request_cpu` to `true` in a project's
configuration to add `request_cpu` to its `project_usage` response. This
works for projects sharing one worker and for dedicated workers. The field
contains `cpu_microseconds` and `sampled_requests`, accumulated since the
worker started. `project_usage` and `project_status` leave both counters
unchanged. Use deltas for a measurement window. Concurrent requests can
advance the two counters between their individual reads.

The meter samples user and system CPU on the handler thread after
authentication and admission. It includes synchronous storage and wake
work on that thread, including work before an operation-level rejection.
It excludes socket and TLS handling, time spent waiting on I/O, idle
reaping, and work on other threads. `sampled_requests` counts requests for
which both clock samples succeeded. The meter provides request CPU
accounting. Dedicated workers and host cgroups provide process and RAM
measurements.

## Dedicated project volumes on Linux

For a hard physical storage boundary, provision a dedicated ext4 filesystem
and mount it at `data_root/<project-id>` before starting the service. Give
the server's operating-system account ownership of that directory and make
it private. Set `max_volume_bytes` in that project's configuration, for
example `5000000000` for a 5 GB ceiling. Size the device or partition on the
host. The server checks its reported filesystem capacity at startup and
on every cold wake.

Both the SQL and document/KV stores must use the same dedicated filesystem.
Startup rejects the shared data-root device, an oversized volume and a
device shared with another project's storage paths. Keep the mounted device
and its size stable while the service is running. The kernel enforces
allocation on the mounted filesystem. The engine's encoded log ceilings
still apply independently and can reject growth before physical exhaustion.

A physical write failure can return `outcome_unknown` if the storage
operation started. Reconcile before retrying a mutation. The
[physical quota drill](../scripts/tests/physical_project_quota.sh) fills a
disposable ext4 project volume using real requests, verifies writes still
work in a neighboring project, and checks that starting without the
required mount does not create a fallback log. The drill requires Linux
loop mounts and passwordless sudo.

### Require encrypted project storage

On Linux, format a dedicated project volume as LUKS2, unlock it using your
host's key management, then mount an ext4 filesystem directly from the mapper.
Set `luks2_volume_uuid` to the lowercase UUID returned by `cryptsetup luksUUID`,
alongside `max_volume_bytes`. The server checks the mapper identity at startup
and on cold wake. Arrange for the mount to be available before starting the
service. At-rest protection applies to files on the encrypted volume while
it is locked. Use separate encryption for exports and backups stored elsewhere.
Host administrators and the running server can read the unlocked filesystem.

The [encrypted volume drill](../scripts/tests/luks2_project_volume.sh) exercises
startup refusal with the wrong UUID and with the volume absent. It checks
that the raw backing image lacks the test plaintext, a wrong key fails,
and the correct key reopens the written data.

### Encrypt active stores in the engine

A project can set `store_key_file` to an absolute path to an operator-owned
private file containing a random 32-byte key. Both its ordinary SQL and
document/KV stores then use AES-256-GCM for active log frames and commit
witnesses. The two stores derive independent keys. File lengths and frame
sizes remain visible. Keep key files outside the project volume and secure
host memory and swap separately.

Enable the option for a new project or restore its verified archives to
new encrypted store directories first. Existing plaintext stores fail
to open under this option. A corrupt encrypted frame or witness causes
the store to fail closed. Use authenticated backup and restore for
migration or key rotation. Native encrypted stores allow up to one
million physical frames and use logical log quotas. Use encrypted standalone checkpoints with the ordinary store API below.
Managed checkpoint and compaction formats can run on the encrypted volume.

### Encrypted backups

Stop or drain the project worker before running the CLI so it can acquire
the ordinary store lock. Make a separate archive for each store. Use a
private file containing a cryptographically random 32-byte key.

```sh
(umask 077 && openssl rand -out backup.key 32)
emda-server encrypted-backup ./data ./data.emda-encrypted ./backup.key
emda-server encrypted-restore ./data.emda-encrypted ./restored-data ./backup.key
```

An archive authenticates its entire log, including stored keys and history.
Backup stages contain ciphertext. Restore writes a normal store to the
chosen volume, so use a protected location and retain the backup key
separately. These commands support ordinary full-log stores up to 1 TiB.
The embedded `encrypted-backup` feature offers the same operations on
`Store` with explicit byte ceilings and structured publication failures.
Set `--max-file-bytes` on backup to bound archive length, and
`--max-log-bytes` on restore to bound the logical output log. Both
commands accept `--max-log-scan-bytes` to bound the logical bytes scanned
by the archive operation. An over-budget operation fails before publishing
the destination. Set a filesystem quota for physical allocation.

For a native encrypted source, add `--store-key-file source-store.key`
to the backup command. To restore directly into a new native encrypted
store, add `--store-key-file destination-store.key` to the restore command.
Archive and live store keys can be independent. The native restore stage
contains ciphertext throughout.

### Maintenance on the project volume

The Linux `emda-maintenance@.service` job uses the same project account
and bounded ext filesystem as the worker. Provision the project mount and
its `data` and `sql` stores before running jobs. Install the unit with
the server template and keep the 32-byte archive key in the project's
operator-owned `live/` directory as `archive.key`. Give it mode 0600
and assign it to the project service UID. The service sees this
directory through a read-only bind mount. Install the
[shared mount point configuration](#linux-isolation-with-systemd)
before starting maintenance jobs.

Drain the project before capturing a consistent offline backup. Save
the operator's maintenance request as `maintenance.json` alongside
that instance's `server.json` and start `emda-maintenance@PROJECT.service`.

```json
{"store":"data","name":"daily-2026-11-28","job":{"operation":"backup","max_file_bytes":10485760,"max_log_scan_bytes":67108864}}
```

Use `store: "sql"` for the SQL log. For a restore use `operation: "restore"`
with `max_log_bytes` and `max_log_scan_bytes`. The tool uses `archives/`
and publishes restores under `recovery/`, both on the project volume.
It rejects a missing or oversized mount, invalid names and off-volume
directories. Restored stores stay separate until explicit operator activation.
The maintenance unit limits a job to 256 MiB and half a CPU. Budget the
worker's 512 MiB separately if it may run alongside maintenance.
An off-host backup copy needs a separate retention quota on its destination.

### Receive an off-host archive

Give each project its own private, dedicated Linux mount on the
destination host. Run `deploy/harbor/archive_receiver.py` there under
the project's backup account over an authenticated operator channel.
Pin the path and capacity in the operator command. Pass the unique
archive name, decimal size and SHA-256 digest of the source.

```sh
timeout 120 python3 deploy/harbor/archive_receiver.py \
  /srv/archives/library 5000000000 daily-2026-11-28 "$archive_bytes" "$archive_sha256"
```

Stream the encrypted archive on stdin. A missing or oversized mount,
truncated transfer, conflicting name or insufficient capacity is refused.
A repeat transfer with matching bytes leaves the original archive in
place. The backup host does not need the decryption key to receive an
archive. Keep it in an independent operator-controlled location and
use `encrypted-restore` to authenticate and reopen the backup.

To verify an archive without writing a restore, run
`emda-server encrypted-verify <archive> <key-file> <max-log-bytes>`
on a verifier with access to the key. The command authenticates frames
and validates the complete log, then reports its verified logical size.
Use a restore drill to also verify the target filesystem and runtime.

### Restore to an archived record boundary

Capture and retain the logical log length from a verified earlier archive.
Use that length with a later archive of the same append-only log lineage.
The cutoff includes records ending at that byte and must land on a
complete record boundary. A multi-key batch is recovered in full or
excluded in full.

Confirm from your backup history that both archives cover the same store
and uninterrupted log generation. Stop if the store was replaced, restored,
compacted or reclaimed between captures, or if its lineage is uncertain.
The restore command sees only the later archive and a byte count. It
cannot verify that the earlier archive is a prefix. A valid boundary from
a different generation can select the wrong state without an error.

Run the complete block with Python 3 and the server on your PATH.

```sh
python3 - <<'PYTHON'
import json
import subprocess

verified = subprocess.check_output([
    "emda-server", "encrypted-verify", "./earlier.emda", "./archive.key", "67108864"
])
cutoff = json.loads(verified)["verified_log_bytes"]
if type(cutoff) is not int or cutoff <= 0:
    raise ValueError("Invalid verified log length")
subprocess.run([
    "emda-server", "encrypted-restore-at", "./later.emda", "./recovered-data",
    "./archive.key", "./new-store.key", str(cutoff), "268435456"
], check=True)
PYTHON
```

The command authenticates and validates the entire later archive,
then restores the selected prefix to a fresh native encrypted store.
The scan budget counts the entire archive's logical log plus three
passes over the selected prefix. The operator selects the cutoff for
one store. For a paired project cutoff, use the authenticated
project manifest described below. Wall-clock selection remains open.

### Back up and restore an entire project

Stop the worker before taking an archive. Pass the directory containing
its `data/` and `sql/` stores. The backup holds both store locks and
publishes a directory containing `data.emda`, `sql.emda` and an
authenticated manifest that binds each archive to its role.

```sh
emda-server encrypted-project-backup ./projects/library ./library.archive \
  ./archive.key 67108864 134217728
emda-server encrypted-project-restore ./library.archive ./library.recovered \
  ./archive.key 67108864 201326592 --store-key-file ./new-store.key
```

Append `--store-key-file ./live-store.key` to the backup command for
native encrypted source stores. The two numeric arguments are logical
byte caps per member. Backup caps the archive file and archive scan;
restore caps the result log and restore scan. Opening a source store
may also replay its capped log before archiving. Provision enough
space for both member outputs and filesystem metadata.

Transfer the complete archive directory over an authenticated operator
channel. Restore validates the pair and stages both stores before
publishing them together. Each recovered store uses a fresh log
identity. Inspect the staged result through a separate worker before
activating it. This recovers the stopped project's state at capture.
In the AtlasServer-to-RyzenServer drill, a new worker reopened all 40
KV values, one document and 40 SQL rows, then acknowledged a new write.

To recover both stores to an earlier capture, keep that capture's
project manifest and a later complete project archive from the same
append-only logs. Use the same archive key for both captures.

```sh
emda-server encrypted-project-restore-at ./library.later ./library.earlier \
  ./library.recovered ./archive.key ./new-store.key 67108864 268435456
```

The earlier path needs only the authenticated manifest. Recovery
validates both later archives and checks that each recorded cutoff
matches the digest and record boundary of its corresponding log
prefix. Both stores publish together. If either prefix differs,
the destination stays absent.

### Ship encrypted log segments

Start from a verified encrypted archive of a single witnessed store.
Use its reported logical byte length as the cursor for an append-only
source. Export sends records after that cursor and binds them to the
SHA-256 digest of the exact preceding log. Transfer the segment over
an authenticated operator channel and apply it against the follower's
current archive.

```sh
emda-server encrypted-segment-export ./data ./next.delta ./archive.key \
  "$verified_log_bytes" 16777216 268435456
emda-server encrypted-segment-apply ./base.emda ./next.delta ./next.emda \
  ./archive.key 134217728 536870912
```

The CLI export acquires the stopped ordinary store's lock. An embedded
owner can call `Store::export_encrypted_log_segment` while the store is
open. It holds the writer barrier only while capturing a synchronized
end. Later writes may proceed while export verifies and copies the prefix
and suffix up to that end. The receiver
authenticates both inputs and publishes a new full archive only after
the merged log verifies. An occupied name is preserved. After a lost
response, verify the published archive and use its length as the next
cursor. Confirmed application means the follower's archive was
synchronized. The source acknowledges foreground writes independently.

The transfer contains only the encrypted suffix. The leader currently
replays its prefix to bind that suffix, and the follower rewrites a full
archive. Segment shipping operates on one store and requires the same
append-only lineage. A compaction or promotion that changes the source
identity requires a new base archive. A live project checkpoint binds
the two independently followed stores for recovery.
The AtlasServer-to-RyzenServer drill applied and restored a 249-byte
segment containing one new write after a 3,935,637-byte base archive.

### Follow a segment inbox

Use a private follower directory and an operator-controlled inbox.
Publish incoming files as `segment-<starting-log-offset>.emda` using the
off-host archive receiver. Configure that inbox with its own storage
capacity. Keep the follower on a dedicated volume and supply its
capacity to the runner.

```sh
python3 deploy/harbor/replica_follower.py ./replica ./inbox \
  ./emda-server ./archive.key 134217728 536870912 initialize \
  --seed ./base.emda --max-volume-bytes 536870912
python3 deploy/harbor/replica_follower.py ./replica ./inbox \
  ./emda-server ./archive.key 134217728 536870912 follow \
  --max-volume-bytes 536870912
```

The runner waits for the segment matching its durable cursor. It uses
two archive slots and advances the cursor only after the Rust tool
confirms the new slot was validated and synchronized. A restart uses
the confirmed slot and may retry work on the other slot. The child
process holds the follower lock until it exits, including after its
parent is terminated. The confirmed archive remains available to
offline restore.

For automatic pulls, start the single-project worker with a private
export socket. The socket and spool parent must already exist with
mode 0700 under the worker UID. Put that directory on a bounded
project filesystem. Create this replication configuration on the
leader:

```json
{
  "directory": "/srv/emda/library/replication",
  "archive_key": "/srv/emda/library/archive.key",
  "max_file_bytes": 16777216,
  "max_scan_bytes": 268435456,
  "timeout_ms": 10000
}
```

```sh
emda-server --replication ./replication.json ./server.json
```

On the follower, pass `--upstream ./upstream.json` to `advance` or
`follow`. The upstream file names the SSH identity or host alias, the
absolute paths to the leader binary and socket, and the store.

```json
{
  "host": "emda-library-leader",
  "binary": "/usr/local/bin/emda-server",
  "socket": "/srv/emda/library/replication/export.sock",
  "store": "data"
}
```

Provision the leader host key in the follower's SSH trust store.
Give the SSH identity access to only that project's export socket
and restrict it to the fixed fetch command. The archive key is kept
on both machines in private files. The follower pulls from its
durable cursor and verifies the segment before advancing. The
private export socket has one handler and closes during a graceful
worker shutdown. A dormant worker is reported as idle and is not
woken by polling. In a separate live AtlasServer-to-RyzenServer drill,
the follower reported idle at the seed cursor, pulled a new acknowledged
write over SSH with a pinned host key, advanced its durable cursor from
3,934,549 to 3,934,635, and restored the write from the resulting archive.

The leader pages through a backlog at complete-record boundaries,
using the smaller of its file cap and the follower's. Allow room
for the largest record or batch and set the scan cap to cover the
verified prefix and each page. If either cap cannot admit the next
record, the follower stops with its current archive and cursor intact.
SSH pulls reuse a private temporary slot in the follower directory.

The optional `follow --page-delay SECONDS` setting waits after
publishing each durable cursor. Its range is zero to 60 seconds
and it defaults to zero. Idle polls still use `--interval`, and
transport retries keep their separate backoff. The
[page-delay comparison](../benchmarks/results/2026-11-29-replication-fanout/README.md#delay-after-confirming-a-page)
measured fewer data pages and lower leader CPU with a 200 ms
delay, with longer catch-up in the tested workload.
A smaller export cap can require more transfer and archive application
rounds. The [paced replication comparison](../benchmarks/results/2026-11-29-replication-fanout/README.md#pacing-and-export-page-capacity)
measured the catch-up and process resource costs of 128 KiB and 1 MiB
leader caps with the same two followers.

The follower can reuse an authenticated OpenSSH connection through its
existing upstream host alias. Assign a separate control socket to each
project and upstream identity. For example, add this option to the
alias configuration on the follower.

```sshconfig
Host emda-library-leader
    ControlPath /run/emda-follower/library/ssh-control
```

Create the parent directory with mode 0700 under the follower's service
account. Run the master as that same account with the alias's pinned
host key and restricted replication identity.

```sh
ssh -Nf -oControlMaster=yes -oBatchMode=yes -oStrictHostKeyChecking=yes emda-library-leader
ssh -O check emda-library-leader
```

Stop the master with `ssh -O exit emda-library-leader` when rotating
the identity or the pinned host key. Establish a fresh connection after
updating the alias. The [SSH reuse benchmark](../benchmarks/results/2026-11-29-replication-fanout/README.md#reusing-authenticated-ssh-connections)
compares connection reuse and fresh connections on the same relay.

The continuous follower retries SSH disconnects, restarts of the leader
worker and timeouts from its confirmed cursor with a delay of up to
60 seconds. Archive validation failures stop the follower for operator
inspection. In the cross-host drills, both a simulated SSH disconnect
and a stopped leader left the cursor unchanged. The running follower
reconnected and recovered the pending write in each case.
The follower also recovered an acknowledged write after the AtlasServer
worker restarted on the same storage with its binary upgraded from
`563c33a9` to `b7242496`. That drill covered one source worker and one
archive follower.
With a 280-byte segment cap, AtlasServer shipped two acknowledged
writes in two pages. RyzenServer advanced to cursor 3,934,723 and
confirmed both writes in the restored archive.

Each archive follower maintains its own durable cursor. Automatic
promotion of archive followers and failover between replication
transports remain open.

### Recover both live-followed stores at one checkpoint

Use the same archive key for the data and SQL followers. Give each
follower a separate state directory and seed archive, and select
`data` or `sql` in its upstream configuration. On the live leader,
the private socket can capture an authenticated common checkpoint:

```sh
umask 077
mkdir ./checkpoint
emda-server replication-fetch /srv/emda/library/replication/export.sock \
  checkpoint 0 4096 > ./checkpoint/manifest
```

The checkpoint holds both writer barriers only while it captures the
witnessed ends. The worker validates and hashes those prefixes after
releasing the barriers. The sum of both prefix lengths must fit the
leader's scan cap. Transfer the checkpoint over the same pinned SSH
channel used for the log segments. Confirm capture succeeded before
using the manifest.

Use `emda-server encrypted-project-checkpoint-info ./checkpoint ./archive.key`
to read the authenticated data and SQL offsets. Once each follower's
`status` reports an end at or beyond its offset, pause the followers
and get their confirmed slots. Pass those two archives and the
checkpoint directory to the restore command:

```sh
emda-server encrypted-project-replica-restore-at ./data-replica/archive-0.emda \
  ./sql-replica/archive-1.emda ./checkpoint ./library.recovered \
  ./archive.key ./new-store.key 67108864 268435456
```

Use the slot numbers actually reported by the followers. An archive
may be newer than the checkpoint. Restore verifies both archives,
compares their prefixes to the checkpoint and publishes the recovered
project atomically. It fails if either archive is behind or diverges.
In the AtlasServer-to-RyzenServer drill, both followers advanced past
the live checkpoint. A fresh worker on RyzenServer opened the recovered
project and returned the checkpoint's KV and SQL values.
The [three-host fanout benchmark](../benchmarks/results/2026-11-29-replication-fanout/README.md)
restored nine paired project copies and checked every expected KV,
document and SQL value.

### Retain checkpoints and select a recovery time

Keep the catalog and both follower directories private and on the same
bounded filesystem. Use an upstream configuration with `"store": "checkpoint"`
and the same pinned SSH identity and archive key as the two followers.
Schedule this command at the desired capture interval:

```sh
python3 deploy/harbor/project_checkpoints.py ./catalog ./emda-server \
  ./archive.key 268435456 tick ./data-replica ./sql-replica \
  ./checkpoint-upstream.json 67108864 8
```

Each tick requests or resumes one checkpoint. It waits for both followers
to reach the recorded offsets, pins their current archive files under
their locks, then verifies the archive pair before publishing it.
The follower can reuse its slots while the catalog retains its own
links. Allow physical space for the configured number of retained pairs,
the follower slots and one incoming pair. The scan cap covers both
full archives and their checkpoint prefixes.

```sh
python3 deploy/harbor/project_checkpoints.py ./catalog ./emda-server \
  ./archive.key 268435456 restore "$RECOVERY_UNIX_NS" \
  ./library.recovered ./new-store.key 67108864
```

The catalog selects the newest confirmed checkpoint observed by the
receiver at or before the supplied Unix time in nanoseconds. Selection
has the granularity of the capture interval and depends on the
receiver's clock. If the target precedes the oldest retained point,
the command leaves the destination absent.
In the AtlasServer-to-RyzenServer drill, the catalog held a pending
point while the followers lagged. It then restored that point from
later archives, excluded subsequent KV and SQL writes, retained two
pairs, and rejected a request for the pruned point.

Use the catalog's health check to alert on a missing or stale recovery
point. The JSON includes checkpoint age, the pending checkpoint time,
each follower's distance from the selected checkpoint, and free bytes on
the catalog filesystem.

```sh
python3 deploy/harbor/project_checkpoints.py ./catalog ./emda-server \
  ./archive.key 268435456 status ./data-replica ./sql-replica 67108864 300
```

Exit status 2 means the recovery point is missing, older than the
configured age, or ahead of the receiver's clock. Exit status 1 means
the check failed. Add `--verify` during a scheduled scrub to revalidate
both archives for the latest retained point within the scan budget.
Follower distance is measured against the pending checkpoint when one
exists and against the latest retained point otherwise. A zero distance
indicates that a follower reached that checkpoint.

### Encrypt a standalone checkpoint

To export an encrypted index checkpoint without a plaintext staging file,
stop the worker and run the operator command. Supply the live key option
for an encrypted source.

```sh
emda-server encrypted-checkpoint ./data ./index.encrypted ./checkpoint.key --store-key-file ./store.key
```

The command prints the trusted digest. Keep it separately from the checkpoint
and provide it, the checkpoint key and the optional store key to
`Store::open_with_encrypted_checkpoint`. The opener verifies the index and
its binding to the witnessed log before replaying the later records.
Keep the matching log available. The checkpoint contains index keys and
locations, while an encrypted backup contains the data itself.

## Economy project data

An economy project opens a single checkpoint-backed data store. Set
`economy_data_bytes` to its total byte quota. KV access is enabled by
default. To use collections on the same store, add `"economy_documents": true`
to that project. Existing roles, collection scopes and schemas still apply.
Only an unscoped admin can create a collection. SQL access requires a separate
`"economy_sql": true` opt-in. [Economy SQL](../deploy/harbor/README.md#economy-sql)
uses the same data directory with its own catalog and lower execution limits. See
[quota, reclaim and operating limits](../deploy/harbor/README.md#economy-documents).

An open economy SQL project can retain one decoded table and up to two
SELECT plans for repeated, unscoped, single-table `sql_read` requests. The server
still checks permissions and reads the current catalog entry in each
transaction. Entries larger than 16 KiB are decoded on demand. Closing
or replacing the store drops this cache.

To bound cached checkpoint blocks per economy project, set
`economy_block_cache_bytes` to 0–8388608 bytes (default 8388608).
Zero disables retention. Ordinary projects reject this option.
See [cache scope and rollback](../deploy/harbor/README.md#economy-block-cache).

## Project sleep and wake

Set `idle_timeout_ms` to 100–86,400,000 for a project to start with its
stores closed and close them again after inactivity. Omit it or set it
to `null` for an always-on project. The idle clock starts at the completion
of the last operation. Active operations retain the project stores until
their transaction result is known. The shared listener, credential table
and idle monitor stay available while project stores are closed. The idle
monitor waits for the next deadline or a project wake. When all
sleep-enabled projects are closed, it sleeps until a project opens.

The server authenticates and authorizes an operation before it can wake a
project. One operation opens and recovers the configured stores under exclusive locks,
using the same limits configured for warm operation. At most
`max_concurrent_wakes` cold opens run across the server (between 1 and 128,
default 2). `max_queued_wakes` (0 to 128, default 0) allows one request per
sleeping project to wait in arrival order when all wake slots are occupied.
A full queue returns `busy`. While a project is waiting for a global
wake slot, closing or undergoing reclaim, another request for its stores
receives `busy` without executing by default. An economy project may
[wait for reclaim](../deploy/harbor/README.md#waiting-for-reclaim) by
setting `economy_reclaim_wait_ms` to 1–500. This consumes existing
admission slots and does not extend request deadlines.
SQL-enabled economy projects also have a separate
[statement and transaction queue budget](../deploy/harbor/README.md#economy-admission).
The optional `economy_admission_wait_ms` accepts 1–500 ms and defaults to
50 ms. Admins can inspect queue refusals in `project_status.economy_admission`.
Once a wake slot is held and the stores
are opening, other admitted requests can share the result. Each waits
up to 100 ms or its own deadline. A wait that reaches the request deadline
returns `timeout`. The 100 ms budget includes reacquiring the project lock
after notification. A follower returns `busy` if that budget expires first
or if another open or reclaim replaced the stores before it acquired a
lease. It can only use the stores published by the opening it joined.
Followers do not start another open on failure.
A queued request that reaches its connection deadline
returns `timeout` and releases its queue slot without opening storage.
Each queued request still holds one connection and one project admission
slot. Size the queue with those limits in mind. Warm operations bypass the
wake scheduler and acquire store handles within the project admission limit.
Failed filesystem or
recovery opens return `unavailable` and delay the next attempt for one
second. The server logs the diagnostic for operators. The store returns the same error when an initialized project's
records log has gone missing. No request is retried by the server. The
regular connection deadline applies before opening, between the two store
opens and before statement execution. A replay already in progress can
outlive it.

Assign a positive `wake_weight` on a project to reserve more of the
shared cold-open budget for a heavier recovery. The default weight is 1.
Both the concurrency limit and `max_total_wake_weight` must admit an open.
Omitting the total gives a budget equal to `max_concurrent_wakes`.
Configuration rejects a zero budget or a project weight that cannot fit.
Queued projects keep their arrival order even when a lighter project behind
the head could fit earlier. The weight is an operator estimate. It does not
change store recovery limits, start-time validation, or warm admission.

Sleeping releases engine handles, locks and in-memory store state in the
shared process. Dedicated worker shutdown, fencing across hosts and measured
cold-start and memory targets remain managed-service work.

## Linux isolation with systemd

Use the [systemd template](../deploy/systemd/emda-server@.service) for one
project per service process. It invokes `--single-project`, which rejects
configurations with multiple projects. Instances receive separate dynamic users,
private state directories, private temporary and device namespaces, restricted
filesystem writes and process, memory and CPU limits.

Choose lowercase instance IDs up to 26 bytes and reserve the corresponding
`emda-<instance>` account names for systemd. Install the binary as
`/usr/local/bin/emda-server` and the unit as
`/etc/systemd/system/emda-server@.service`. Use a distinct unprivileged
port and one project entry per instance. For an instance named `example`,
provide `server.json`, `tls-cert.pem` and `tls-key.pem` as root-owned files
in `/etc/emda/projects/example/`. Configure the following values in
`server.json` in addition to the project limits above.

```json
{
  "bind": "127.0.0.1:7443",
  "data_root": "stores",
  "tls_cert": "tls-cert.pem",
  "tls_key": "tls-key.pem"
}
```

For live credentials in this Linux deployment, put the operator-owned file at
`/etc/emda/projects/example/live/credentials.json` and set `credentials_file` to
`/run/emda-live/credentials.json`. The template mounts the `live/` directory
read-only in the project's mount namespace. Keep the project configuration
directory root-only. Give the service read access to the mounted directory and
digest file, and keep write access with the operator. Since the directory is
mounted, atomic file replacements become visible at the same service path.

Install the shared empty mount point before starting projects with live
credentials. The tmpfiles configuration recreates it on subsequent boots
and avoids a directory-creation race on systemd versions affected by
[systemd issue 29690](https://github.com/systemd/systemd/issues/29690).

```sh
sudo install -m 0644 deploy/systemd/emda-live.conf /etc/tmpfiles.d/emda-live.conf
sudo systemd-tmpfiles --create /etc/tmpfiles.d/emda-live.conf
```

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now emda-server@example.service
```

With `--single-project`, relative TLS paths are resolved alongside
`server.json`. The data root is relative to the service working directory.
systemd receives readiness after successful initialization and socket bind.
SIGINT and SIGTERM close the listener and wait for admitted connections to
finish. The server then joins the idle monitor, including an in-progress
idle close, before closing any remaining economy stores. An idle monitor
panic or an economy store still held after the shutdown wait makes the
server exit unsuccessfully. The template allows 90 seconds for stopping before systemd can
force termination.

The template allows one CPU, uses a 384 MiB memory pressure threshold and
512 MiB hard ceiling, and allows 48 tasks. Keep the connection cap under the
task limit with headroom for the listener, idle monitor and engine threads.
Set host-specific limits in a systemd drop-in. The engine's own log quotas
still apply. For a hard physical state-directory quota, use a quota-enabled
project volume or `StateDirectoryQuota=` on systemd 258+ with filesystem
project quotas enabled. A service can start on a filesystem that cannot
enforce that directive, so verify quota enforcement on the actual deployment.
[systemd filesystem quota settings](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#StateDirectoryQuota=)

The [Linux isolation test](../scripts/tests/systemd_project_isolation.sh)
starts two temporary instances, checks both directions of file access,
checks cgroup limits and runs authenticated requests over TLS. Run it only
on a disposable systemd host with passwordless sudo. The unit stays running
with its listener even if the project's engine stores sleep.

## Conditional key edits (0.8 development)

On unsharded projects in either profile, supply the SHA-256 of the previous
value bytes as 64 hex characters. Only compare-put accepts `"missing"` to
insert if absent. A successful edit returns null. A mismatch or a conflicting
write returns `conflict`. A value changed and restored to identical bytes
can still match. A zero-length value has its own digest and is distinct
from absence. Prefix write permission and the project write gate still apply.
Do not automatically retry a conflict or an uncertain result.

## Offline plain log verification

Before upgrading, stop the service and preserve a separate copy of each
generation, including V3 extended attributes. Use the candidate binary as
the store owner with stable, trusted parent directories. Run once per
ordinary data and SQL directory, or once for the shared economy data store.
The last argument is optional and must be a trusted, lowercase SHA-256 of
the exact records.log generation. Set the decimal byte ceiling to the
largest log you intend to inspect.

```sh
emda-server verify-plain-log "$store_dir" 1073741824
emda-server verify-plain-log "$store_dir" 1073741824 "$expected_sha256"
```

The directory must be private. The command takes the existing store lock
exclusively and reads the entire witnessed plain V2 or V3 log, including
superseded entries and batch children. It refuses an unwitnessed tail.
Legacy, preallocated and natively encrypted stores are outside its scope.
Success prints JSON with `log_bytes`, `operations` (each batch child counts
once), `sha256` and `expected_sha256_checked`. On failure stop the upgrade,
preserve the files and investigate the diagnostic. No repair is attempted.

A prior economy fold could incorporate damaged bytes into its prefix
digest. This scan checks record checksums independently of the checkpoint.
It cannot prove freshness, recover discarded history, validate indexes or
establish agreement with acknowledged application state. Compare against
independent receipts and a verified restore. A hash taken from the same
suspect file only checks consistency between reads.

## Portable single-log restore (0.8 development)

For an authenticated V2 or V3 archive on a new host, including a Linux V3
economy backup going to macOS, stop the worker and run on a private volume.

```sh
emda-server encrypted-restore ./data.emda ./restored/data ./archive.key --new-witness v2
emda-server rebuild-economy-data ./restored/data
```

For a Linux LUKS2 project, verify placement before restoring plaintext.
Append `--luks2-volume-uuid UUID` to the rebuild command using the trusted
`luks2_volume_uuid` from project configuration. The command checks the
directory's mapper and all three restored files before writing. Without
the option it performs no mapper check. Keep the mount stable during recovery.

The second command is only for economy projects. Create the private parent
first and leave the data destination absent. The new store is plaintext.
This option cannot be combined with `--store-key-file`. It creates a new
identity, preserves the record bytes and installs a V2 sidecar. Start a
fresh backup chain. Do not reuse old checkpoints, segments or replicas.
Normal restore continues to enforce the original witness requirements.
See the [cross-host drill](../benchmarks/results/2026-12-12-cross-host-restore).
