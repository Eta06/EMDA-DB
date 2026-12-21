# Cryptography qualification evidence

## Decision

On 2026-12-21, the downloaded RC1 ARM64 server passed the
[encrypted volume drill](LUKS2_DRILL.md#linux-evidence) and
[systemd isolation checks](../benchmarks/results/2026-12-21-rc1-review/strict-systemd.log).
Both ordinary and economy worker pairs negotiated X25519MLKEM768 and
TLS_AES_256_GCM_SHA384. All four listeners refused both classical-only
and AES-128-only offers. The tests checked local isolation and credential
reload on a disposable Ubuntu guest. The SHA-256 in each log identifies
the executable. These tests do not establish x86-64 systemd behavior or
replace the [independent review](RC1_SECURITY_EVIDENCE_REVIEW.md).

To replay the systemd checks on a disposable Linux VM with sudo, run

```sh
bash scripts/tests/systemd_project_isolation.sh --strict-hybrid-tls --profile both /path/to/emda-server
```


The [management chain rehearsal](../benchmarks/results/2026-12-14-management-chain-crl/)
tested revocation of either the client or its intermediate and failed reloads
on macOS and Linux development builds. Repeat against the signed candidate.

**`acceptance:cryptography` remains open.** The initial audit inspected `41ce2e16`. A [follow-up run at 3ce170a6](../benchmarks/results/2026-12-13-contracts-tls/) exercised local TLS, revocation, key management and encrypted restore. The matrix below records the earlier evidence and remaining candidate checks.

The governing requirements are [`acceptance:cryptography`](RELEASE_PLAN.md) and the [post-quantum migration checks](PROJECT_ISOLATION.md#post-quantum-migration-checks). A passing test in source, a recorded run on an older binary, and a passing run on the final artifact are different evidence states.

The [Linux package rehearsal](../benchmarks/results/2026-12-14-linux-sdk-tls/)
at `797f118d` covers Node and Rust chain revocation directly and through
Harbor ingress, management rotation, both SDK suites and same-host
archive restore against the same extracted development server. Signed
candidate checks and independent review remain open.

## Trust-anchor lifetime

On [Linux x86-64](../benchmarks/results/2026-12-13-package-rotation/) and
macOS arm64 (development server `febe8ae9…`), the
[chain](../scripts/benchmarks/tls_chain_rotation.py) and
[management](../scripts/benchmarks/tls_management_rotation.py) probes rejected
expired ML-DSA-65 intermediates in both directions. Python and Node rejected
expired server roots. The Rust client, Harbor ingress connecting to a worker
and the management gateway authenticating a client accepted a configured
expired root with the same key.

The [runtime checks](../benchmarks/results/2026-12-13-trust-window/) now
enforce the intersection of all configured CA lifetimes on the three PEM
paths, including unused roots. Keep the [operator preflight](SELF_HOSTED_SERVER.md#live-listener-certificate-rotation)
to avoid service interruption. Rust callers passing prebuilt trust anchors
must manage their own deadlines. Repeat on the signed candidate and review
the rotation schedule before sign-off.

## Evidence matrix

| Area | Positive evidence | Negative evidence | Scope and remaining gap |
| --- | --- | --- | --- |
| Direct TLS | The [0.9.0 Linux run](../benchmarks/results/2026-12-13-09-shipped/tls/linux.log) negotiated TLS 1.3, `X25519MLKEM768` and AES-256-GCM with ECDSA P-256 and ML-DSA-65 and completed authenticated status requests. The [release workflow](../.github/workflows/release.yml#L134) runs the pilot on the unpacked package. | The same run refuses X25519-only and AES-128-only peers, wrong roots, wrong names and expired leaves. [`strict_tls_rejects_classical_clients_and_rejects_bad_frames`](../tests/service.rs#L1033) also requires an explicit TLS alert. | Published 0.9.0 and local fixtures only. Repeat on the intended signed candidate. No external TLS terminator is qualified. |
| Harbor, both TLS legs | The [worker-side capture](../benchmarks/results/2026-12-13-harbor-worker-tls/probe-linux.log) records group, cipher and server signature at the ingress-to-worker leg; the client-facing leg is recorded too. [CRL results](../benchmarks/results/2026-12-13-tls-identity/linux-worker-crl.log) preserve data and activate a replacement route only with valid trust. | Classical-only and AES-128-only offers are refused on both legs. Wrong worker roots/names, expired leaves, revoked serials and stale, damaged or foreign CRLs refuse writes without changing the marker. [`ingress_requires_hybrid_tls_before_forwarding_to_worker`](../tests/service.rs#L4554) checks worker-side reasons. | Real processes use loopback and a local relay, with ephemeral issuers. External proxies, deployed chains and the current signed candidate remain unqualified. |
| Management mTLS and delegated keys | The [0.9.0 run](../benchmarks/results/2026-12-13-09-shipped/tls/linux.log) checks both mTLS signatures, hybrid KEX, AES-256-GCM, live data-key issue/rotation/revocation, account rotation and live server/client trust replacement. | It rejects missing certificates, unrelated issuers, expired or revoked clients, bad CRLs, classical-only/AES-128-only peers, bad tokens, cross-project access and write escalation. The [service regression](../tests/service.rs#L4048) covers grants, token claims and reload behavior. | [Private three-level server and client chains](../benchmarks/results/2026-12-13-point-frame/identity/README.md) rotated under live mTLS on Linux and macOS. Local issuers and tokens only. Certificate discovery/distribution and an external identity provider are not exercised. |
| ML-DSA identity, rotation and revocation | The [identity pilot](../benchmarks/results/2026-12-13-tls-identity/README.md) records Python, Node and Rust interoperability with ML-DSA-65 root/leaf fixtures on macOS and Linux. Management ML-DSA trust/CRL replacement is recorded. Direct and ingress [live reload tests](../tests/service.rs#L4726) check held-session behavior and retired trust. | Wrong roots/names, expired leaves, revoked leaves, invalid CRLs and mismatched reload keys have expected refusals. The pre-revocation CRL control demonstrates that an older list can still authorize a subsequently revoked leaf. | [Three-level private ML-DSA rotation](../benchmarks/results/2026-12-13-package-recovery/rotation/README.md) passed on direct, ingress and worker with Python on Linux and macOS. Worker trust changes required ingress restarts. [Node and Rust clients](../benchmarks/results/2026-12-13-point-frame/identity/README.md) checked fresh direct and ingress connections across the same trust stages. Deployed issuers remain untested. Automatic CRL distribution, rollback prevention and revalidation of existing sessions/cached routes are open. |
| Management federation | The [service test](../tests/service.rs#L4048) accepts a correctly scoped RS256 access token and checks federation grants and subject revocation. | Tampered signatures, wrong token type, issuer, audience, subject, client, expiry and not-before values are rejected. The [verifier](../src/bin/emda_server/key_api/federation.rs#L129) pins configured keys and token headers to RSA/RS256. | [Two-key rotation](../src/bin/emda_server/key_api/federation/tests.rs) passed through account reload and authorization. The live mTLS test also checks overlap, retirement, an unknown key ID, a mismatched signer and refusal of none, RS384 and HS256. External issuer interoperability remains open. ML-DSA federation is neither implemented nor qualified by this evidence. |
| Native ordinary-store encryption | [`native_encrypted_store_preserves_transactions_and_rejects_plain_opens_and_exports`](../tests/encrypted_backup.rs#L631) checks encrypted log/witness data, reopen, authenticated backup and native restore. [Encrypted checkpoint coverage](../tests/encrypted_backup.rs#L773) recovers a witnessed suffix. The [service test](../tests/service.rs#L4498) reopens a native encrypted project. | Wrong live/checkpoint keys, plaintext opens, corrupt frames/witnesses and plaintext exports fail; wrong-key opens leave files unchanged. | Ordinary-store scope only. Economy and managed-checkpoint confidentiality still depends on the project volume. A complete operator key-rotation/recovery drill on the candidate is not recorded. |
| LUKS2 project volumes | [`luks2_project_volume.sh`](../scripts/tests/luks2_project_volume.sh) now covers [maintenance backup, restore and reopening](LUKS2_DRILL.md) as well as raw-image checks. [`VolumeGuard`](../src/bin/emda_server/project.rs#L778) binds device, capacity and LUKS UUID at startup/cold wake; [maintenance](../src/bin/emda_server/maintenance.rs#L37) places archives and recovery on the checked project volume. | The drill expects wrong UUID and absent-volume startup refusal, no fallback log, wrong-key refusal and no plaintext marker in the backing image. A [unit test](../src/bin/emda_server/project.rs#L4548) covers mapper identity parsing. | [Linux ARM64 evidence](LUKS2_DRILL.md#linux-evidence) covers ordinary and economy maintenance, restore, offline economy rebuild and reopening. The extended run at `1b917b1a` also covers native encrypted restore interruption, off-volume staging refusal and cold wake. Signed candidate replay remains open. |
| Encrypted backup and restore | [Round-trip/authentication tests](../tests/encrypted_backup.rs#L315), the [v0.8 fixture](../tests/encrypted_v08_fixture.rs#L21), and [`cross_host_restore.py`](../scripts/cross_host_restore.py#L83) cover ordinary/economy restore, native-key migration, post-restore writes and archive immutability. The release workflow invokes the drill. The [published 0.9.0 recovery](../benchmarks/results/2026-12-13-09-shipped/README.md) and [009477df rehearsal](../benchmarks/results/2026-12-13-linux-package-rehearsal/README.md) are recorded runs. | Wrong archive keys and separately damaged manifest/data/SQL/economy members produce six expected refusals; lower-level tests assert no destination publication after wrong-key or corruption failures. | Recorded recovery is same-host and does not enforce LUKS on the generic CLI destination; the documentation explicitly says it writes a normal store to a chosen volume. Missing-key-file and lost-store-key no-publication cases, and a full old-key → new-key service drill, are absent. |
| Release provenance | [0.9.0 provenance verification](../benchmarks/results/2026-12-13-09-shipped/README.md) binds both assets to the tag, commit and release workflow. The [attest/publish jobs](../.github/workflows/release.yml#L224) verify the exact tested bytes before publication. | Wrong source tag and wrong signer workflow checks failed as expected for both 0.9.0 assets; see [verification.json](../benchmarks/results/2026-12-13-09-shipped/verification.json). | The [0.9.0 signer inventory](../benchmarks/results/2026-12-13-09-shipped/signers.json) records P-256 signing and Rekor keys and P-384 issuer and root certificates. The workflow adds no explicit post-quantum release signature, so quantum-resistant distribution is not supported by this evidence. |
| Cost and memory | [Direct wake measurements](../benchmarks/results/2026-12-13-identity-cost/README.md) record handshake timing, first-GET wake latency and memory for P-256/ML-DSA-65 on macOS. [Harbor worker measurements](../benchmarks/results/2026-12-13-harbor-worker-identity/README.md) record Linux wake, throughput and worker memory; [handshake bytes](../benchmarks/results/2026-12-13-tls-identity/probe.log) are captured separately. | Expected refusals in the functional runs guard against measuring a fallback handshake. | These are older local builds, not the current signed artifact. No matched per-hop candidate measurement covers direct, client→ingress, ingress→worker and management, including peak RAM of each relevant process. |
| Independent review | This audit identifies evidence and gaps. | — | No independent reviewer sign-off on a candidate, its artifact digests and the resulting claim wording was found. This is an explicit release blocker. |

Established classical dependencies include the X25519 component of hybrid KEX, AES-256-GCM, operator-selected RSA/ECDSA chains, RS256 federation, and operator-managed raw 32-byte store/archive keys. ML-DSA-65 interoperability is local pilot evidence, not deployed issuer support. Repeat the 0.9.0 signer inventory for the candidate.

## Close now with existing harnesses

1. **Bind TLS and backup evidence to the final artifact.** Verify the signed candidate's provenance, unpack it, and run the same [release TLS command](../.github/workflows/release.yml#L203) with Python, Node, Rust, `--management`, `--harbor`, `--worker-crl` and `--require-ml-dsa`. Run the separate `--router-volume` probe on its required private ext4 mount. Require every positive operation and named refusal, preserved markers after rejected writes/restart, and matching executable/BUILD-INFO digests. Preserve complete logs and runtime versions. Run both phases of `cross_host_restore.py` on that binary and require exact archive/source hashes, six counted refusals with no destinations, successful rebuild/restart and post-restore writes.
2. **Execute the active-volume drill.** Run `scripts/tests/luks2_project_volume.sh` with the candidate binary on an authorized disposable Linux host. Preserve its output plus binary digest, kernel, cryptsetup, filesystem and mount details. Require both profile success messages and successful cleanup.
3. **Record the signer inventory from the actual candidate attestation.** Capture signer and chain algorithms/key sizes, timestamp or transparency-log algorithms and roots, tool versions and independent verification output. Keep the claim limited to hybrid session confidentiality unless each additional signature layer is separately qualified.

Record the exact signed artifacts and results before accepting these steps.

## Live gateway rollover rehearsal

On macOS arm64 the service suite passed 36 tests with the server sources
at `7b3232ca` and the extended test below. The test uses two locally
generated RSA-2048 keys for one issuer and one running gateway. It replaces
`accounts.json` atomically without a TLS reload. The new token fails
before overlap, both work during overlap, and only the replacement works
after retirement. The replacement remains forbidden on the second project.
The HS256 case uses the RSA public key as the MAC key. All refusal cases
require the expected server response over authenticated TLS.

```sh
cargo test --locked --features server,packed-sql --test service \
  remote_key_gateway_requires_client_certificate_and_management_grant -- --exact
```

This exercises the source-built gateway with a synthetic issuer. The
external identity provider and signed package still require qualification.

## Missing tests and design/operations closures

Priority order after the existing-harness runs:

1. **Encrypted recovery replay.** Repeat the [three LUKS2 passes](LUKS2_DRILL.md#linux-evidence) on the signed candidate. Check staged data and SQL with the service key before activation. Restore can encrypt the destination with a different valid key. Project maintenance checks the project volume. Require the configured UUID with `--luks2-volume-uuid` for the separate offline economy rebuild. The interruption covers staged writes, with publication and physical power loss still untested.
2. **Full-chain ML-DSA and live rotation.** Repeat the private root → intermediate → leaf cases for direct, ingress, worker and management on the signed candidate, including overlap and retirement of roots. Positive assertions: authenticated operation, expected signature/group/cipher at each termination and preserved data. Negative assertions: wrong or expired intermediate/root, revoked leaf or intermediate, mismatched key and retired root fail; hybrid/AES-256 policy remains enforced after every reload. A real issuing chain or explicitly scoped private-intermediate result is needed to close issuer support.
3. **CRL operations.** The [listener preflight](../scripts/check_listener_tls.py)
   accepts repeatable `--crl` inputs. The [ML-DSA chain test](../scripts/tests/test_tls_chain_rotation.py)
   checks leaf and intermediate revocation, missing and expired lists, and
   refusal of trust certificates in CRL inputs. [Linux and macOS checks](../benchmarks/results/2026-12-13-listener-chain/)
   also cover the presented certificate order and the publisher using
   one listener identity for both handshakes. This covers staged identities
   only. The [macOS run](../benchmarks/results/2026-12-14-python-chain-crl/) of the [live Python test](../scripts/tests/test_tls_chain_rotation.py)
   exercises `check_server_crl_chain=True` on direct and Harbor front-end
   connections. It requires rejection of a revoked leaf or intermediate,
   expired lists and missing lists, then checks the original value after
   trust repair. Harbor readiness supports this option separately. Repeat on
   the signed candidate with deployed trust. The [worker chain trials](../benchmarks/results/2026-12-14-worker-chain-crl/)
   cover revoked intermediate and leaf certificates on the Rust
   ingress-to-worker leg. Verify the configured policy on every route and
   coordinate both list updates during issuer rotation.
   The [SDK trials](../benchmarks/results/2026-12-14-sdk-chain-crl/) cover
   both single requests and new sessions with the Rust two-list constructor
   and Node PEM arrays. Repeat with operator-issued chains and the signed package.

   The [local operator procedure](CRL_OPERATIONS.md) passed [Linux and macOS tests](../benchmarks/results/2026-12-13-crl-rollout/) for direct Python, a fixed Harbor worker route and management reload. Repeat with the candidate, all deployed clients and routes, including expiry renewal and restart/reload. Positive: current lists block only revoked credentials while siblings work. Negative: stale/missing/damaged lists fail closed where configured, and an older still-valid list cannot restore access under the advertised operational control. Automatic distribution, intermediate revocation and anti-rollback require implementation or a documented enforced operational mechanism; a test-only change cannot establish them.
4. **External federation and candidate replay.** Repeat the rollover with the deployment issuer and the signed candidate. Record which issuers support the required access-token profile and key rotation.
5. **Candidate cost matrix.** The [c07758c6 rehearsal](../benchmarks/results/2026-12-13-installed-wake/) covers direct, Harbor and management, including stopped workers and a separate first-session CPU check. Repeat on the signed candidate. On the packaged target platform, interleave P-256 and ML-DSA-65 trials with fresh chains. Record client→server and server→client handshake bytes, cold/wake request latency and peak RAM for direct, both Harbor legs and management, with process/binary digests, sample counts and raw results. The [Linux development package measurements](../benchmarks/results/2026-12-13-linux-route-cost/) cover both profiles, fixed Harbor routes and management mTLS. They include whole worker exchanges and separate handshake probes. Repeat against the signed package and measure actual systemd worker startup separately.
6. **Independent sign-off.** After the candidate runs are complete, have an independent reviewer inspect the exact revision, binary/archive digests, raw positive/negative results, classical dependencies, unresolved limitations and precise public claim. Link that review here before checking `acceptance:cryptography`.

## Release claim boundary

Current evidence supports saying that the published 0.9.0 binary and other specifically recorded local test binaries negotiated hybrid TLS and passed the scoped controls in their logs. It does not close qualification for the current/final candidate, deployed ML-DSA issuance, encrypted LUKS recovery, post-quantum federation or post-quantum release signing. Any public statement must name the tested component, platform, revision and artifact digest and retain these limitations.
