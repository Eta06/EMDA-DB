# CRL operations

This runbook documents the local operator mechanism for validating and
atomically replacing explicitly configured X.509 certificate revocation lists
(CRLs) across EMDA-DB direct clients, Harbor worker routes and management
gateways. It addresses the operational gap recorded in
[CRYPTO_QUALIFICATION.md](CRYPTO_QUALIFICATION.md#missing-tests-and-designoperations-closures)
(item 3) without claiming protocol features that EMDA-DB does not implement.

## Consumer formats and activation rules

EMDA-DB does not fetch CRLs over the network or track CRL numbers in its server
or SDK runtimes. Every revocation check is explicitly configured on disk and
reloaded or restarted according to the component:

| Consumer | Explicit configuration | Target `--format` | Activation after atomic replacement | Held sessions / caches |
| --- | --- | --- | --- | --- |
| Python SDK direct client | `check_server_crl=True` or `check_server_crl_chain=True`, `ca_file` ([sdk/python/README.md](../sdk/python/README.md)) | `pem-bundle` (CA certs + required PEM CRLs) | Recreate every `Client` and close open sessions (`open_session()` reloads `ca_file`; single-request `Client` reuses its construction-time `SSLContext`) | Existing `Session` instances keep their handshake identity until closed |
| Node.js SDK direct client | `serverCrl` alongside `ca` ([sdk/node/README.md](../sdk/node/README.md)) | `pem` (one PEM CRL per issuer) | Reload the file in the application, recreate every `Client`, and close open sessions | Shared `SecureContext` and open sessions are not refreshed in place |
| Rust SDK direct client | `Client::with_ca_pem_and_server_crl` or `Client::with_ca_pem_and_server_chain_crls` ([SELF_HOSTED_SERVER.md](SELF_HOSTED_SERVER.md#rust-server-certificate-revocation)) | `der` (one list for leaf mode, two for chain mode) | Re-read the files, rebuild `Client`, and close open sessions | Existing sessions are not revalidated |
| Harbor router readiness probe | `route.json` `"check_server_crl": true` or `"check_server_crl_chain": true`, `ca_file` ([deploy/harbor/README.md](../deploy/harbor/README.md#on-demand-routing)) | `pem-bundle` (CA certs + required PEM CRLs) | Each new readiness attempt reloads `ca_file` | Does **not** recheck cached routes or existing connections; drain and restart the router to evict a cached worker route |
| Harbor ingress static worker route | `ingress.json` `projects[].worker_crl` and optional `worker_issuer_crl` alongside `ca_file` ([deploy/harbor/README.md](../deploy/harbor/README.md#worker-certificate-revocation)) | `der` (one per configured issuer, `<= 1 MiB` each) | **Restart ingress.** `SIGHUP` reloads only the client-facing listener certificate/key, not worker trust or `worker_crl` | Worker TLS session resumption is disabled when `worker_crl` is set, but worker trust is read only at startup |
| Harbor ingress KV group shards | Active/candidate manifest `shards[].route.worker_crl` and optional `worker_issuer_crl` ([SELF_HOSTED_SERVER.md](SELF_HOSTED_SERVER.md#switch-harbor-ingress-to-an-activated-kv-layout)) | `der` (one per configured issuer, `<= 1 MiB` each) | **Restart ingress** for a same-generation CRL update, or activate a new-generation candidate manifest; all shards must share one policy and replacement layouts cannot weaken it | Same-generation candidate rewrites do not refresh the active layout |
| Management gateway (`key-api-tls`) | `gateway.json` `"client_crl"` and optional `"client_issuer_crl"` alongside `"client_ca"` ([SELF_HOSTED_SERVER.md](SELF_HOSTED_SERVER.md#management-client-certificate-revocation)) | `der` (one or two DER CRLs, `<= 1 MiB` each) | Send `SIGHUP` (`kill -HUP`) and verify stderr logs `emda-server key API TLS configuration reloaded` (if deployed with systemd `LoadCredential=`, restart the service instead) | An already-admitted connection can finish its single request; enabling/disabling either list or changing paths requires a restart |

## Local publication tool (`scripts/publish_crl.py`)

Use [`scripts/publish_crl.py`](../scripts/publish_crl.py) on each host to verify
and atomically replace a single local CRL target file. Before touching
`--target`, the tool enforces:

1. **Regular-file and size hygiene:** Opens inputs non-blockingly (`O_NONBLOCK`),
   refuses FIFOs/directories/empty files, rejects symlinks at `--target`, rejects
   world-writable modes, and enforces the `1 MiB` DER ceiling matching
   `emda-server`.
2. **Single full CRL structure:** Accepts a PEM or DER staged `--crl`, rejects
   concatenated PEM lists, trailing DER bytes, CRLs without an X.509
   `CRL Number` extension, delta CRLs (`Delta CRL Indicator`), and indirect or
   partial scopes (`Issuing Distribution Point` restrictions). Rejects `--ca`
   files that already contain an `X509 CRL` block so `pem-bundle` outputs cannot
   accumulate duplicate lists.
3. **Issuer signature and authority checks:** Verifies the CRL signature strictly
   against the configured `--ca` (or an explicit `--issuer` intermediate CA
   verified to chain to `--ca`) using OpenSSL with `-no-CAfile -no-CApath
   -no-CAstore`. Requires the signing certificate to have `CA:TRUE`,
   `Key Usage: CRL Sign`, a valid `[notBefore, notAfter)` window at the check
   time, and a matching `subjectKeyIdentifier` when the CRL carries an
   `authorityKeyIdentifier`.
4. **Freshness checks:** Requires `lastUpdate <= now` (within optional
   `--max-clock-skew-seconds`), `nextUpdate > lastUpdate`, and
   `nextUpdate > now + --min-validity-seconds`.
5. **Anti-rollback against the current file:** Acquires an exclusive advisory
   lock (`flock`) on the target's parent directory, parses the existing target
   file in `--format`, verifies it was signed by the same issuer certificate,
   and requires:
   - `candidate.crl_number > current.crl_number` (strictly monotonic; rejects
     both lower and equal CRL numbers, preventing replay of an older
     still-valid pre-revocation list), and
   - `candidate.last_update >= current.last_update`.
   - Omitting `--initial` fails closed if `--target` does not exist; passing
     `--initial` fails closed if `--target` already exists.
   - An **expired** existing target is accepted as the rollback baseline so
     expiry renewal succeeds as long as the replacement has a strictly higher
     CRL number, non-decreasing `lastUpdate`, and fresh `nextUpdate`.
   - A **corrupted or unparseable** existing target fails closed instead of
     silently resetting monotonicity.
6. **Optional preflight checks:**
   - `--expect-valid-cert PATH` (repeatable): verifies a sibling credential
     passes strict OpenSSL chain + CRL verification under the candidate CRL.
   - `--expect-revoked-cert PATH` (repeatable): verifies the credential is valid
     *without* the CRL and fails specifically with `certificate revoked` (error
     23) *with* the candidate CRL.
   - `--chain PATH --key PATH --hostname HOST`: reuses
     [`scripts/check_listener_tls.py`](../scripts/check_listener_tls.py) to run
     the hybrid TLS 1.3 (`X25519MLKEM768` + `TLS_AES_256_GCM_SHA384`) listener
     preflight, then repeats the in-memory hybrid TLS handshake with
     `ssl.VERIFY_CRL_CHECK_LEAF` enabled against the staged CA + CRL bundle.
7. **Atomic replacement.** The tool writes a temporary file beside the
   target, applies the existing mode or `--mode` (default `0600` on
   `--initial`), syncs the file, replaces the target and syncs the directory.
   The new inode belongs to the publisher. Verify the service can read it.
   A file sync failure leaves the original in place. If directory sync fails
   after replacement, the new file is visible but crash durability is unknown.
   Inspect the installed digest and CRL number, resolve the filesystem error
   and confirm directory sync before reloading. Avoid blind retries because
   the publisher will reject an already installed CRL number.

## Operational rollout procedures

Serialize all CRL deployments per host and prevent out-of-band file copies,
backup restores, or configuration-management reverts from overwriting a target
file without going through `publish_crl.py`.

### 1. First-time provisioning (`--initial`)

Stage the CA bundle (`ca.pem`, certificates only) and the initial signed full
CRL (`staged.crl` or `staged.der`) on the host, then provision the target file:

```sh
python3.15 -B scripts/publish_crl.py \
  --crl staged/issuer-crl-01.der \
  --ca /etc/emda/trust/issuer-ca.pem \
  --target /etc/emda/management/client-crl.der \
  --format der \
  --initial \
  --mode 0640 \
  --min-validity-seconds 3600 \
  --expect-valid-cert staged/sibling-client.pem \
  --purpose sslclient
```

A single list works for a dedicated CA signing management clients directly.
The gateway checks every non-anchor certificate. When an intermediate
signs clients, follow the [two-list procedure](#management-clients-with-an-intermediate).
Always set `--purpose sslclient` for management client checks.

For server leaf checks with a three-level hierarchy, pass
`--issuer /etc/emda/trust/intermediate-ca.pem` while keeping `--ca` pointed at
the root trust bundle.

When using `--chain`, `--key` and `--hostname`, the publisher checks the
[presented chain](SELF_HOSTED_SERVER.md#live-listener-certificate-rotation)
and repeats the handshake with leaf revocation enabled against the same
in-memory listener identity. It prints the verified fingerprint only after
both checks pass. Keep the staged files fixed until deployment. Replacing
the files during verification does not test the replacement.

### 2. Direct clients (Python, Node.js, Rust)

For Rust chain mode, stage two DER files as for the Harbor worker below.
Use [the two-list constructor](SELF_HOSTED_SERVER.md#rust-server-certificate-revocation).
For Node, provide both signed PEM lists as separate `serverCrl` array
elements. Replace both files as a set before constructing clients.
The single-list examples below assume a root-signed server leaf.

For Python chain checks on a three-level hierarchy, stage a PEM bundle
containing the trusted root certificate and both signed full CRLs. Use
`check_listener_tls.py` with the root as `--ca` and each issuer's list as
a separate `--crl`. Deploy the complete bundle atomically and enable
`check_server_crl_chain=True`. The single-list publisher command below
would replace the bundle with only one list. Avoid using it on that target.
Repeat the same procedure for Harbor readiness when configured for chain
checks. This setting does not change the Rust ingress-to-worker verifier.

1. Stage the new CRL on each client host and run `publish_crl.py` with the
   format matching that SDK (`pem-bundle` for Python, `pem` for Node.js, `der`
   for Rust). When updating a server CRL and you have a valid server leaf (and
   revoked leaf), pass `--expect-valid-cert` and `--expect-revoked-cert` (plus
   `--chain`/`--key`/`--hostname` on hosts that hold the listener pair to also
   run the `check_listener_tls.py` hybrid TLS preflight):

   ```sh
   # Python SDK (check_server_crl=True, ca_file bundle)
   python3.15 -B scripts/publish_crl.py \
     --crl staged/server-crl.der \
     --ca /etc/emda/trust/server-ca.pem \
     --target /etc/emda/client/server-ca-with-crl.pem \
     --format pem-bundle \
     --min-validity-seconds 3600 \
     --expect-valid-cert staged/active-server.pem \
     --expect-revoked-cert staged/revoked-server.pem \
     --purpose sslserver --hostname db.example.org

   # Node.js SDK (serverCrl)
   python3.15 -B scripts/publish_crl.py \
     --crl staged/server-crl.der \
     --ca /etc/emda/trust/server-ca.pem \
     --target /etc/emda/client/server.crl \
     --format pem \
     --min-validity-seconds 3600 \
     --expect-valid-cert staged/active-server.pem \
     --expect-revoked-cert staged/revoked-server.pem \
     --purpose sslserver --hostname db.example.org

   # Rust SDK (Client::with_ca_pem_and_server_crl)
   python3.15 -B scripts/publish_crl.py \
     --crl staged/server-crl.der \
     --ca /etc/emda/trust/server-ca.pem \
     --target /etc/emda/client/server.der \
     --format der \
     --min-validity-seconds 3600 \
     --expect-valid-cert staged/active-server.pem \
     --expect-revoked-cert staged/revoked-server.pem \
     --purpose sslserver --hostname db.example.org
   ```

2. Reload or restart each client process so every `Client` instance is
   recreated from the updated file and all existing `emda-session-v1` sessions
   are closed.
3. Verify a fresh connection against a valid sibling server succeeds and a
   connection against the revoked server fails before any request is sent.

### 3. Harbor (router readiness, static ingress routes, KV groups)

Harbor separates router readiness (`route.json` leaf or chain policy) from
ingress-to-worker forwarding (`worker_crl` and optional `worker_issuer_crl`). Update both when both are enabled:

1. **Router readiness bundle.** Use the two-list staging procedure in
   section 2 for chain checks. The following example publishes a single
   list for leaf checks only.

   ```sh
   python3.15 -B scripts/publish_crl.py \
     --crl staged/worker-crl.der \
     --ca /etc/emda/harbor/worker-ca.pem \
     --target /etc/emda/harbor/worker-readiness-bundle.pem \
     --format pem-bundle \
     --min-validity-seconds 3600 \
     --expect-valid-cert staged/healthy-worker.pem \
     --expect-revoked-cert staged/revoked-worker.pem \
     --purpose sslserver --hostname localhost
   ```

   If a worker certificate was just revoked and a route is already cached in
   `route.py`, drain and restart the router so the cached route is evicted and
   re-probed against the new bundle.

2. **Ingress `worker_crl` (`der`):** Publish to the configured `worker_crl`
   path for every affected static route in `ingress.json` and every shard in a
   KV group layout:

   ```sh
   python3.15 -B scripts/publish_crl.py \
     --crl staged/worker-crl.der \
     --ca /etc/emda/harbor/worker-ca.pem \
     --target /etc/emda/harbor/worker-issuer.der \
     --format der \
     --min-validity-seconds 3600 \
     --expect-valid-cert staged/healthy-worker.pem \
     --expect-revoked-cert staged/revoked-worker.pem \
     --purpose sslserver --hostname localhost
   ```

   For chain mode, add `--issuer` pointing at the intermediate certificate
   when publishing the leaf list. Publish the root-signed list separately
   to `worker_issuer_crl` using the root CA and the same validity policy.
   Stage both files under new paths before selecting them together. Check
   both lists with `check_listener_tls.py` and exercise a fresh read through
   the staged ingress. Never replace one issuer's list with the other's.

3. **Restart Harbor ingress** (rolling restart across replicas if applicable).
   Do **not** rely on `SIGHUP`: `SIGHUP` on `harbor-ingress` reloads only the
   client-facing listener identity and leaves existing worker trust and
   both worker CRL settings unchanged in memory.
4. For KV groups, confirm every shard retains `worker_crl` in the active
   manifest (and any pending replacement candidate). Live layout activation
   rejects mixed policies and reductions from chain to leaf or off.
5. **Post-rollout verification:** Run a real authenticated read through ingress
   to a healthy sibling worker (must succeed) and confirm a revoked worker
   returns `unavailable` without altering stored data.

### 4. Management gateway (`key-api-tls`)

#### Management clients with an intermediate

Before first startup, configure `client_ca` with just the root, set
`client_issuer_crl` to the first target below and `client_crl` to the second.
Use a private staging directory and serialize updates.

```sh
set -e
python3.15 -B scripts/publish_crl.py --crl staged/root.der \
  --ca /etc/emda/management/client-ca.pem --format der --purpose sslclient \
  --target /etc/emda/management/client-issuer-crl.der \
  --min-validity-seconds 3600 --initial
python3.15 -B scripts/publish_crl.py --crl staged/intermediate.der \
  --ca /etc/emda/management/client-ca.pem --issuer staged/intermediate.pem \
  --management-issuer-crl /etc/emda/management/client-issuer-crl.der \
  --target /etc/emda/management/client-crl.der --format der --purpose sslclient \
  --min-validity-seconds 3600 --expect-valid-cert staged/operator-sibling.pem --initial
```

For updates omit `--initial` on existing files. Each rename is atomic.
A crash between renames can leave a mixed pair. Verify both files before
restart or reload, then follow steps 2–4 below. Adding the second path
requires a restart. If the root revokes the intermediate, restrict access
and deploy that revocation immediately even though the second command
will reject the retired issuer. Provision a replacement chain separately.

#### Direct client issuer and common reload checks

1. Publish the replacement DER CRL to the `client_crl` path configured in
   `gateway.json`:

   ```sh
   python3.15 -B scripts/publish_crl.py \
     --crl staged/management-clients-crl.der \
     --ca /etc/emda/management/client-ca.pem \
     --target /etc/emda/management/client-crl.der \
     --format der \
     --min-validity-seconds 3600 \
     --expect-valid-cert staged/operator-sibling.pem \
     --expect-revoked-cert staged/operator-revoked.pem \
     --purpose sslclient
   ```

2. Signal the running gateway (or restart the systemd unit if `LoadCredential=`
   is used, because `LoadCredential=` exposes startup copies):

   ```sh
   kill -HUP "$gateway_pid"
   ```

3. Inspect stderr for `emda-server key API TLS configuration reloaded`.
   - If stderr logs `emda-server key API TLS reload failed, keeping previous
     configuration`, the gateway kept its prior TLS and CRL state and a newly
     revoked client remains able to connect until fixed. Restrict management
     access, resolve the error, and re-verify before reopening access.
4. **Post-rollout verification:** Probe the gateway with a valid sibling client
   certificate (expect authenticated `list` success) and with the revoked
   client certificate (expect `TLS_ALERT_CERTIFICATE_REVOKED`). Revoke any
   compromised management tokens or federated subject grants separately via
   `emda-server key-accounts`.

### 5. Scheduled expiry renewal and recovery

- **Routine renewal:** Re-issue a fresh full CRL with a strictly incremented
  `crlNumber` well before `nextUpdate` (for example, at half the CRL lifetime)
  and run `publish_crl.py` with `--min-validity-seconds` on every host, then
  apply each component's reload/restart step above.
- **After expiry:** Because configured CRL verifiers fail closed once
  `nextUpdate` passes, connections will be refused until renewed. Run
  `publish_crl.py` normally (without `--initial`): it allows replacing an
  expired current file as long as the replacement is fresh, signed by the same
  issuer, has `candidate.crl_number > current.crl_number`, and has
  `candidate.last_update >= current.last_update`.
- **Damaged target file:** `publish_crl.py` refuses to overwrite a corrupted
  target file automatically so tampering cannot reset monotonicity. To recover,
  verify the highest previously published `crlNumber` from deployment logs or
  the CA's `crlnumber` counter, remove the damaged local file under operator
  control, and re-provision with `--initial --min-crl-number <last_known + 1>`.

## Verification drill

Run the disposable local test suite for `scripts/publish_crl.py` (uses temporary
directories only, no repository or remote writes):

```sh
python3.15 -B -m unittest -v scripts/tests/test_publish_crl.py
```

Set `EMDA_SERVER=/path/to/emda-server` to also execute the live management
gateway SIGHUP reload and rollback-refusal check inside the same suite:

```sh
EMDA_SERVER=./target/release/emda-server \
  python3.15 -B -m unittest -v scripts/tests/test_publish_crl.py
```

The drill checks:

- **Positive:** Initial provisioning (`--initial`), atomic replacement across
  `der`, `pem`, and `pem-bundle` for ECDSA P-256 and ML-DSA-65 (plus 3-level
  chains via `--issuer`), permission preservation, expiry renewal, sibling
  acceptance with revoked-leaf refusal, `check_listener_tls.py` hybrid TLS +
  `VERIFY_CRL_CHECK_LEAF` preflight, and live `key-api-tls` SIGHUP reload when
  `EMDA_SERVER` is provided.
- **Negative:** Missing target without `--initial`, `--initial` on an existing
  target, replay of an older still-valid pre-revocation CRL, replay of the same
  CRL number, backdated `lastUpdate`, tampered signatures, foreign issuers,
  issuer swaps against an existing target, CAs lacking `CA:TRUE` or `CRL Sign`,
  expired CAs, stale/future CRLs, missing `CRL Number`, delta/indirect CRLs,
  trailing DER bytes, concatenated PEM lists, CRL-contaminated `--ca` bundles,
  corrupt targets, symlinks, FIFOs, oversized DER files, and mismatched leaf or
  listener preflight expectations.

## Limitations

- **No automatic distribution:** `publish_crl.py` is strictly a local host
  tool. Delivering staged CRLs across direct clients, Harbor routers/ingress
  hosts, and management gateways remains the operator's deployment responsibility.
- **Operational anti-rollback only:** Neither `emda-server`, Harbor, nor the
  SDKs persist a highest-seen CRL number. Rollback protection against an older
  still-valid list holds only while every write to the configured CRL file is
  gated through `publish_crl.py` and host permissions block direct overwrites
  or stale backup restores.
- **Server leaf revocation.** The Rust single-list client and Harbor leaf-only verifier
  (`only_check_end_entity_revocation()`) and Python's `check_server_crl=True`
  alone do not check intermediate CA revocation. Revoking a
  compromised intermediate CA requires rotating trust anchors and restarting or
  reloading affected components per
  [SELF_HOSTED_SERVER.md](SELF_HOSTED_SERVER.md#live-listener-certificate-rotation).
- **No active-session or cached-route revocation:** Replacing a CRL on disk and
  reloading/restarting affects new handshakes only where documented above.
  Close open direct sessions, recreate SDK clients, drain/restart Harbor
  routers, and restart Harbor ingress to enforce revocation immediately.
- **Full CRLs.** Each `key-api-tls` gateway accepts up to two lists. Each Harbor
  worker route accepts one or two full DER CRLs (`<= 1 MiB` each). Delta CRLs,
  indirect/partial CRLs, OCSP, and CDP network fetching are not supported.
- **Opt-in enforcement:** Omitting CRL configuration leaves revocation checks
  disabled. Explicit JSON `null` is rejected by `emda-server`, and explicit
  empty/undefined/null `serverCrl` is rejected by the Node.js SDK.
- **Qualification boundary:** Passing local disposable tests does not by itself
  close `acceptance:cryptography`. Candidate artifact evidence and independent
  sign-off remain governed by
  [CRYPTO_QUALIFICATION.md](CRYPTO_QUALIFICATION.md).
