# EMDA-DB 1.0.0-rc.1 Defensive Security Evidence Review

## Reviewer Identity, Date, and Status

- **Review date:** 2026-12-21
- **Reviewer identity:** Automated AI reviewer (defensive release-evidence audit only)
- **Approval status:** **Not external approval and not human sign-off.** This report is an automated, read-only technical audit of local release evidence. It does **not** satisfy the independent external reviewer sign-off gate required by [CRYPTO_QUALIFICATION.md](CRYPTO_QUALIFICATION.md), [RELEASE_PLAN.md](RELEASE_PLAN.md) (`acceptance:cryptography`), or [RC_CHECKLIST.md](RC_CHECKLIST.md).
- **Overall recommendation:** **Keep `acceptance:cryptography` OPEN.** Retain narrow, artifact-scoped claim wording until all open verification gaps and external human review are closed on the exact final tag artifacts.

## Scope and Exclusions

### In scope

Read-only inspection of:

1. The repository at `main` (`0fc4149c511c00bc56c64507c10d41f04ba553e4`) and git history spanning the referenced qualification commits (`77efcefe`, `090b6826`, `88db7d62`, `a63bc884`, and `0fc4149c`), specifically:
   - [CRYPTO_QUALIFICATION.md](CRYPTO_QUALIFICATION.md)
   - [PROJECT_ISOLATION.md](PROJECT_ISOLATION.md)
   - [RELEASE_PLAN.md](RELEASE_PLAN.md)
   - [RC_CHECKLIST.md](RC_CHECKLIST.md)
   - [RELEASE_RISKS.md](RELEASE_RISKS.md)
   - [CRL_OPERATIONS.md](CRL_OPERATIONS.md)
   - [../.github/workflows/release.yml](../.github/workflows/release.yml)
   - [../deploy/systemd/emda-server@.service](../deploy/systemd/emda-server@.service)
   - [../scripts/tests/systemd_project_isolation.sh](../scripts/tests/systemd_project_isolation.sh)
   - [../scripts/tests/luks2_project_volume.sh](../scripts/tests/luks2_project_volume.sh)
   - [../scripts/cross_host_restore.py](../scripts/cross_host_restore.py)
   - [../scripts/publish_crl.py](../scripts/publish_crl.py)
   - [../scripts/dependency_review.py](../scripts/dependency_review.py)
   - [../scripts/check_packaged_tls.py](../scripts/check_packaged_tls.py)
   - [../scripts/benchmarks/tls_identity_pilot.py](../scripts/benchmarks/tls_identity_pilot.py)
   - [../scripts/benchmarks/tls_chain_rotation.py](../scripts/benchmarks/tls_chain_rotation.py)
   - [../scripts/benchmarks/tls_management_rotation.py](../scripts/benchmarks/tls_management_rotation.py)
   - [../scripts/benchmarks/tls_route_cost.py](../scripts/benchmarks/tls_route_cost.py)
   - [../scripts/benchmarks/tls_management_cost.py](../scripts/benchmarks/tls_management_cost.py)
   - [../scripts/tests/test_crl_rollout.py](../scripts/tests/test_crl_rollout.py)
   - [../scripts/tests/test_tls_management_rotation.py](../scripts/tests/test_tls_management_rotation.py)
   - [../benchmarks/results/2026-12-21-rc1-review/README.md](../benchmarks/results/2026-12-21-rc1-review/README.md)
2. The offline `a63bc884/security-review/` evidence bundle (`18` manifest-tracked files plus `SHA256SUMS`).

### Exclusions

- No cryptanalysis, primitive evaluation, or vulnerability research was performed.
- No network access was used: live GitHub Actions logs (`run 50703397539`), Sigstore TUF trust-root verification (`Fulcio` intermediate/root chain and `Rekor` public key), and live `OSV` re-queries were not executed.
- No compiled release archive (`emda-db-1.0.0-rc.1-x86_64-unknown-linux-gnu.tar.gz`), extracted `emda-server` executable, `BUILD-INFO.json`, or full GitHub workflow log is contained inside `security-review/`; those artifacts could not be hashed or executed from the `security-review/` directory alone.
- No privileged Linux VM drills (`luks2_project_volume.sh`, `strict-ordinary.sh`, `strict-economy.sh`) were executed.
- No git repository writes, commits, or tag operations were performed.

## Exact Evidence Identity

| Artifact / Reference | Identifier / SHA-256 | Notes |
| --- | --- | --- |
| Target source commit (`security-review/commit`) | `a63bc884791d87755f83cdcade97c06bb9b0c0c5` | Commit timestamp `1797813290` (`2026-12-21T00:34:50Z`) |
| Repository `HEAD` inspected (`main`) | `0fc4149c511c00bc56c64507c10d41f04ba553e4` | 6 commits ahead of `a63bc884` (`2026-12-21T16:45:44Z`) |
| `security-review/SHA256SUMS` (manifest itself) | `8f82e62e51db626028577054e7f2569ab1f85d55184319f4c4e7034516c93404` | All 18 listed files verified `OK` locally |
| `emda-db-1.0.0-rc.1-x86_64-unknown-linux-gnu.tar.gz` (claimed) | `3bcd0591bb0dd890a26f108c89f371b5f1330b04a6b794950b059b5a14bd9553` | Matches `package.sha256`, provenance DSSE subject, `main-signers.json`, `verified-dependencies.json`, and `downloads.sha256`; tarball absent from `security-review/` |
| `SHA256SUMS` release asset (copied as `package.sha256`) | `fe520276ee6c368552421a1717b225a0338a65cf159b5d76bd1962cdbb69d8f2` | Verified locally on `security-review/package.sha256`; matches provenance DSSE subject and `main-signers.json` |
| Linux x86-64 `emda-server` executable (claimed) | `4a864e2fe1310866390d8e23d93d15020a162dbea5386ed2fa926f72b22aa364` | Consistent across `routes.json`, `gateway.json`, `summary.py`, and `verified-dependencies.json`; binary absent from `security-review/` |
| Linux x86-64 `BUILD-INFO` (claimed) | `baf3ad3be0454e5b333505f09697f423b816193d5016cac99720024dc90215f4` | Recorded in `verified-dependencies.json`; file absent from `security-review/` |
| Linux ARM64 `emda-server` executable (`arm-build-info`, `luks2.log`) | `7bd9b0350fb66f7d113382ca6acd73d4a25a9a3834991662c11fd563c076c0d9` | Built at `090b6826`, `rustc 1.100.0`, `GLIBC_2.38`, `Linux 7.3.0-10-generic aarch64`; binary absent from `security-review/` |
| GitHub Actions qualification run | `Eta06/EMDA-DB` run `50703397539` (attempt 1) | `workflow_dispatch` on `refs/heads/main`, `.github/workflows/release.yml`, unpublished build |
| Fulcio ephemeral signing leaf cert (`SHA-256` DER) | `7a7bc6e6777ebac658875c9acf194e735b688678504f6bc507fe1ff42f93cc2b` | `prime256v1`, valid `2026-12-21T01:18:39Z` to `01:28:39Z` |
| Rekor transparency log entry | Log index `4520598442`, integrated `1797815919` (`2026-12-21T01:18:39Z`) | `https://rekor.sigstore.dev`, `PKIX_ECDSA_P256_SHA_256` / `SHA2_256` |

## Reproducible Local Verification Steps and Results

Every check below was executed offline in read-only mode on 2026-12-21.

### 1. Evidence bundle integrity (`SHA256SUMS`)

```sh
(cd <evidence-dir>/security-review && shasum -a 256 -c SHA256SUMS)
```

- **Result:** All 18 entries passed (`OK`):
  - `REVIEW.md` (`aa66deff…`)
  - `SHA256SUMS.provenance.json` (`a3ada882…`)
  - `arm-build-info` (`18507eb2…`)
  - `chain-results.txt` (`19826064…`)
  - `commit` (`47dab2ac…`)
  - `emda-db-1.0.0-rc.1-x86_64-unknown-linux-gnu.tar.gz.provenance.json` (`a3ada882…`)
  - `gateway.json` (`f8c23355…`)
  - `luks2.log` (`4138a937…`)
  - `main-signers.json` (`ea847762…`)
  - `package.sha256` (`fe520276…`)
  - `routes.json` (`993180b0…`)
  - `strict-economy.log` (`3f5f1535…`)
  - `strict-economy.sh` (`c621ad14…`)
  - `strict-ordinary.log` (`3f5f1535…`)
  - `strict-ordinary.sh` (`e64364d8…`)
  - `summary.py` (`dd8f9337…`)
  - `summary.txt` (`cc43408a…`)
  - `verified-dependencies.json` (`73aa0b21…`)
- **Notable observations:**
  - `SHA256SUMS.provenance.json` and `emda-db-1.0.0-rc.1-x86_64-unknown-linux-gnu.tar.gz.provenance.json` are byte-identical (`cmp` exit 0) because `actions/attest` attested both subjects in a single in-toto DSSE statement.
  - `strict-ordinary.log` and `strict-economy.log` are byte-identical (`3f5f1535…`), 4 lines each, with no profile, binary hash, architecture, or timestamp metadata.

### 2. Recomputed TLS benchmark summary (`summary.py` vs `summary.txt`)

```sh
(cd <evidence-dir>/security-review && diff -u summary.txt <(python3 summary.py))
```

- **Result:** Exit code `0` (exact byte-for-byte match with all assertions enabled; `benchmarks/results/2026-12-21-rc1-review/summary.txt` also matches `security-review/summary.txt` byte-for-byte).
- **Recomputed medians and full min/median/max spread from raw `routes.json` (`n=32` samples per cell, `n=64` worker exchanges per Harbor cell) and `gateway.json` (`n=32` samples per signature):**

| Path / Profile | Signature | Connect / Handshake µs (min / med / max) | Wake / Request µs (min / med / max) | Total µs (min / med / max) | Warm GET µs (min / med / max) | Peak RSS / VmHWM MiB (trial pair) | Client→Server / Server→Client B (med) | Worker Exchange B (med sent / recv) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Ordinary direct | P-256 | 2418.9 / **2967.6** / 3572.0 | 547.9 / **797.6** / 3056.9 | 3029.0 / **3918.1** / 6201.5 | 132.0 / **206.1** / 374.7 | worker 9.06, 8.77 (max **9.06**) | **1518.0** / **2359.0** | — |
| Ordinary direct | ML-DSA-65 | 3305.4 / **4094.1** / 5062.9 | 521.8 / **829.2** / 3262.1 | 3827.2 / **5034.1** / 7277.9 | 134.0 / **209.3** / 598.4 | worker 8.76, 9.05 (max **9.05**) | **1518.0** / **15847.0** | — |
| Ordinary via Harbor | P-256 | 2576.4 / **2960.3** / 3916.0 | 2211.7 / **2901.3** / 6423.1 | 4937.9 / **5966.2** / 10119.1 | 1418.7 / **1942.5** / 2776.6 | worker 8.84, 8.91 (max **8.91**); ingress 7.00, 6.91 (max **7.00**) | **1518.0** / **2356.0** | **1700.0** / **2538.0** |
| Ordinary via Harbor | ML-DSA-65 | 3617.2 / **4527.5** / 9504.3 | 2650.0 / **4048.6** / 7485.6 | 6519.8 / **8424.4** / 16490.7 | 1873.2 / **2711.9** / 8258.4 | worker 9.03, 8.90 (max **9.03**); ingress 6.77, 6.75 (max **6.77**) | **1518.0** / **15843.0** | **1700.0** / **16026.0** |
| Economy direct | P-256 | 2505.0 / **3021.0** / 3680.2 | 876.1 / **1359.5** / 2735.6 | 3381.1 / **4485.2** / 6016.9 | 127.8 / **203.2** / 324.5 | worker 9.74, 9.40 (max **9.74**) | **1518.0** / **2360.5** | — |
| Economy direct | ML-DSA-65 | 3469.3 / **4613.8** / 7272.3 | 1068.7 / **1315.9** / 2782.0 | 4627.5 / **6070.8** / 8833.9 | 150.1 / **230.1** / 745.3 | worker 9.67, 9.40 (max **9.67**) | **1518.0** / **15847.0** | — |
| Economy via Harbor | P-256 | 2362.7 / **2849.0** / 3670.0 | 2307.0 / **3331.1** / 5942.7 | 4669.7 / **6290.5** / 9042.2 | 1314.6 / **1936.9** / 2831.1 | worker 9.54, 9.73 (max **9.73**); ingress 6.93, 6.88 (max **6.93**) | **1518.0** / **2356.5** | **1700.0** / **2538.0** |
| Economy via Harbor | ML-DSA-65 | 3218.1 / **4114.4** / 4924.0 | 2777.2 / **3607.9** / 6472.8 | 6501.8 / **7820.8** / 10158.6 | 1604.8 / **2130.7** / 3213.2 | worker 9.51, 9.83 (max **9.83**); ingress 7.00, 6.88 (max **7.00**) | **1518.0** / **15843.0** | **1700.0** / **16026.0** |
| Management gateway mTLS | P-256 | 1599.6 / **1812.7** / 2375.4 | 482.0 / **591.9** / 1168.2 | 2170.4 / **2493.0** / 3611.1 | — | server VmHWM 7.00, 6.90 (max **7.00**) | **2546.0** / **2394.0** | — |
| Management gateway mTLS | ML-DSA-65 | 2766.4 / **3947.1** / 7273.5 | 513.7 / **694.1** / 990.1 | 3452.3 / **4704.7** / 8131.1 | — | server VmHWM 6.97, 6.71 (max **6.97**) | **16035.0** / **15883.0** | — |

- **Additional measurement checks:**
  - Platform for both `routes.json` and `gateway.json`: `Linux-6.12.118+deb13-amd64-x86_64-with-glibc2.41`, Python `3.15.3`, OpenSSL `3.5.10 1 Dec 2026`.
  - `gateway.json` records `first_connection` (warm-up `issue` call excluded from the 16 timed `list` samples per gateway) at `55.9–67.2 ms` (P-256) and `51.4–56.5 ms` (ML-DSA-65), and 3-level DER certificate sizes of `400/438/472 B` (P-256) vs `5524/5562/5598 B` (ML-DSA-65) — explaining the ~6.7× increase in server-to-client handshake bytes (`2.36 KiB` -> `15.85 KiB`) and ~6.3× increase in client-to-server mTLS bytes (`2.55 KiB` -> `16.04 KiB`).
  - `routes.json` has `restart_worker` absent/false on all 16 trials (`samples` have only `connect_us`, `wake_get_us`, `total_us`, `warm_get_us`, with no `start_us`): it measured **in-process storage sleep/wake (`idle_timeout_ms: 250`)**, not cold worker process restarts (`--restart-worker`) and not systemd unit cold starts.

### 3. Local cryptographic & structural verification of provenance and signer inventory

Using Python + local `openssl x509` / `openssl dgst` against `SHA256SUMS.provenance.json`, `package.sha256`, and `main-signers.json`:

- **Verified offline:**
  - DSSE PAEv1 signature over the in-toto statement verifies cleanly (`Verified OK`) against the public key in the embedded Fulcio leaf certificate (`7a7bc6e6…`, `prime256v1`).
  - SHA-256 of the decoded DSSE payload (`735050e28547761993871d1aaaf52dfdc38b60fa3630978cc0ad3ca0dac3a2b9`) matches the `payloadHash` in the Rekor entry's `canonicalizedBody`.
  - The PEM verifier certificate inside the Rekor `canonicalizedBody` matches the bundle's embedded Fulcio leaf DER (`7a7bc6e6…`).
  - Fulcio leaf X.509 extensions match `verificationResult`: SAN `https://github.com/Eta06/EMDA-DB/.github/workflows/release.yml@refs/heads/main`, OIDC issuer `https://token.actions.githubusercontent.com`, trigger `workflow_dispatch`, source/build commit `a63bc884791d87755f83cdcade97c06bb9b0c0c5`, run invocation `https://github.com/Eta06/EMDA-DB/actions/runs/50703397539/attempts/1`, visibility `public`.
  - Both DSSE subjects match `package.sha256` (content `3bcd0591…` and file digest `fe520276…`) and `main-signers.json`.
- **Not verifiable offline without Sigstore trust root / network / release assets:**
  - The v0.3 Sigstore bundle embeds only the leaf certificate (not the Fulcio intermediate/root chain or Rekor public key), and `timestampVerificationData` is empty (relying on Rekor `integratedTime` `1797815919`). Offline verification cannot independently re-check the Fulcio intermediate/root chain, Rekor inclusion proof/SET signature, or the negative `gh attestation verify` identity controls recorded in `main-signers.json`.
  - Signer inventory (`main-signers.json`): Leaf `prime256v1` signed with `ecdsa-with-SHA384`; Fulcio issuer and root `secp384r1` (`ecdsa-with-SHA384`); Rekor log `PKIX_ECDSA_P256_SHA_256` (`SHA2_256`). **Software distribution signing is 100% classical ECDSA; there is no post-quantum release signature.**

### 4. Source-revision and dependency-input cross-checks

```sh
git diff --stat 77efcefe..a63bc884
git diff --stat 090b6826..a63bc884
git diff --stat a63bc884..HEAD
```

- **`77efcefe` -> `a63bc884`:** Engine, server runtime, TLS benchmark scripts, and Python SDK were verified unchanged. Only `Cargo.toml` (`license = "Apache-2.0"` -> `license-file = "LICENSE"`), license/notice/packaging files, docs, and one test-only commit string in `src/bin/emda_server/protocol/wire_tests.rs` changed. All 6 file hashes recorded in `routes.json` (`sdk/python/emda_db.py`) and `gateway.json` (`tls_management_cost.py`, `tls_management_rotation.py`, `tls_chain_rotation.py`, `tls_identity_pilot.py`, `upgrade_drill.py`) match `77efcefe`, `a63bc884`, and `HEAD` (`0fc4149c`).
- **`090b6826` -> `a63bc884`:** `8` files changed: docs (`COMPATIBILITY.md`, `LINUX_RELEASE.md`, `RELEASE_PLAN.md`, `VERSIONING.md`), `scripts/package_linux_release.py`, `scripts/tests/test_package_linux_release.py`, `scripts/tests/fixtures/sdk_wire_rc.json`, and `src/bin/emda_server/protocol/wire_tests.rs`. `Cargo.lock` (`c58063bc…`) and `Cargo.toml` (`a68d8f8b…`) match `arm-build-info` and `verified-dependencies.json`.
- **`a63bc884` -> `HEAD` (`0fc4149c`):** `25` files changed across 6 commits, including `scripts/package_linux_release.py`, `scripts/package_harbor_web.py`, `apps/lens/package.sh`, `.github/workflows/apps.yml`, `.github/workflows/platforms.yml`, and `.github/workflows/rc1-mac.yml`.
- **`verified-dependencies.json` input hashes:** All 5 `inputs_sha256` entries (`Cargo.lock`, `Cargo.toml`, `apps/harbor/assets/LICENSES.txt`, `apps/harbor/package-lock.json`, `fuzz/Cargo.lock`) match `a63bc884` and `HEAD`. `osv.checked == 214` (`99` `crates.io` + `115` `npm`, `67` in `linux_release.crates_io` for features `["packed-sql", "server"]`, `0` matches at `2026-12-21T01:19:03Z`).
- **Systemd script diff (`scripts/tests/systemd_project_isolation.sh` vs `strict-ordinary.sh` / `strict-economy.sh`):**
  - `strict-ordinary.sh` diverges from the committed `scripts/tests/systemd_project_isolation.sh` in 4 ways: enables `"require_hybrid_kex": True` (repo script still has `False`), increases `data_log_bytes` from `8192` to `65536`, asserts `TLSv1.3` + `TLS_AES_256_GCM_SHA384` on client connections, and adds a `systemctl restart` persistence check.
  - `strict-economy.sh` differs from `strict-ordinary.sh` solely by adding `"economy_data_bytes": 16777216`.

## Findings by Severity

### Blocking (prevent closing `acceptance:cryptography` or publishing a tag)

1. **[B-1] No independent human/external review sign-off.**
   - *Evidence:* `REVIEW.md` explicitly records "No independent approval has been recorded", and `CRYPTO_QUALIFICATION.md` / `RELEASE_PLAN.md` make independent review an explicit release blocker. This automated review does not satisfy external approval.
2. **[B-2] Provenance is for an unpublished `refs/heads/main` `workflow_dispatch` build at `a63bc884`, while `main` (`0fc4149c`) has moved 6 commits ahead including packaging changes.**
   - *Evidence:* Both provenance files attest `workflow_dispatch` on `refs/heads/main` at `a63bc884`, not a `refs/tags/v1.0.0-rc.1` tag push. Furthermore, `scripts/package_linux_release.py` changed in `a63bc884..0fc4149c`, and `RELEASE_PLAN.md` requires fresh package and provenance checks after packaging/release-file changes. Also note `verificationResult.verifiedIdentity.issuer` in the saved JSON has `"regexp": ".*"` (the tighter OIDC/issuer pinning relies on the `gh attestation verify` flags recorded in `main-signers.json` rather than `verifiedIdentity.issuer`).
3. **[B-3] `security-review/` omits the primary x86-64 TLS downgrade, CRL, mTLS, and encrypted backup/restore logs, as well as the release archive and binary.**
   - *Evidence:* `chain-results.txt` contains 53 `PASSED` lines drawn exclusively from `tls_chain_rotation.py` (lines 1–40) and `tls_management_rotation.py` (lines 41–53). Every `REJECTED` line (including `reject_downgrade` classical/AES-128 refusals, broken/expired chains, expired root refusals, and client alert codes) was stripped from the excerpt. None of the output from `tls_identity_pilot.py` (direct/Harbor/management downgrade refusal, `--worker-crl`, layout CRLs, live management CRL reload), `check_packaged_tls.py` (`test_crl_rollout`, `test_publish_crl`, `test_tls_management_rotation` client chain CRLs, `test_tls_chain_rotation`), or `cross_host_restore.py` (six archive corruption/wrong-key refusals and post-restore writes) is included in `security-review/`. Without the complete workflow log for run `50703397539` (and the archive/binary to verify local hashes), an offline reviewer inspecting `security-review/` alone cannot independently confirm those positive or negative results.

### High (material coverage or documentation gaps)

4. **[H-1] Native LUKS2, encrypted restore interruption, and systemd isolation evidence is ARM64-only from `090b6826`, with unattributed systemd logs and non-hybrid LUKS2 TLS.**
   - *Evidence:* `arm-build-info` and `luks2.log` cover ARM64 binary `7bd9b035…` (`090b6826`), not the x86-64 candidate `4a864e2f…`.
   - `luks2_project_volume.sh` line 120 configures `"require_hybrid_kex": False` with a self-signed RSA-2048 certificate, so the LUKS2 drill does not exercise strict hybrid TLS simultaneously with volume enforcement.
   - `strict-ordinary.log` and `strict-economy.log` are byte-identical 4-line files (`3f5f1535…`) lacking binary SHA-256, host kernel/architecture, systemd version, profile name, or measured RSS/CPU values — preventing independent cryptographic binding of those logs to a specific binary or host.
   - `strict-ordinary.sh` and `strict-economy.sh` use self-signed RSA-2048 certs, assert `TLSv1.3` + `TLS_AES_256_GCM_SHA384` only (never checking negotiated `X25519MLKEM768` group or downgrade refusal), and verify `memory.max == 512 MiB` (not the documented `64 MiB` economy target).
   - Meanwhile, the committed `scripts/tests/systemd_project_isolation.sh` still sets `"require_hybrid_kex": False` and lacks the restart/TLS assertions used in the `strict-*.sh` variants.
5. **[H-2] Third-party and runtime coverage gaps beyond `verified-dependencies.json` (dated OSV query).**
   - *Evidence:* `verified-dependencies.json` queries OSV (`2026-12-21T01:19:03Z`) only for `crates.io` (`99`) and `npm` (`115`) lockfile coordinates. It does **not** inventory or check:
     - Vendored C/assembly code inside `aws-lc-sys 0.47.0` (AWS-LC/BoringSSL) and `ring 0.17.14` (note both `aws-lc-rs 1.19.0` and `ring 0.17.14` are present in the Linux server dependency graph).
     - Host/container runtime and system libraries: `glibc` (`2.38`/`2.41`), system OpenSSL (`3.5.10` / `4.1.0`), Python (`3.15.3`), Node.js (`24`), `systemd`, `cryptsetup` (`2.8.7`) / `dm-crypt` / Linux kernel (`6.12`/`7.3`).
     - CI/build supply chain: Rust/LLVM toolchains (`rustc 1.85.0`, `1.89.0`, `1.100.0`), pinned GitHub Actions and Docker container image (`python@sha256:b70a7fb3…`), `uv` managed Python downloads, and non-Linux preview artifacts (`Lens-universal.zip`, macOS DMGs, Harbor Web ZIP, ARM64 tarballs, PyPI/npm packages listed in `downloads.sha256`).
6. **[H-3] `docs/CRYPTO_QUALIFICATION.md` is stale relative to `a63bc884` / `2026-12-21` evidence.**
   - *Evidence:* `docs/CRYPTO_QUALIFICATION.md` still summarizes 0.9.0 and 2026-12-13/14 local development rehearsals (`41ce2e16`, `3ce170a6`, `797f118d`, `1b917b1a`, `c07758c6`, `7b3232ca`) and does not yet reference the `a63bc884` qualification run, `main-signers.json`, or `benchmarks/results/2026-12-21-rc1-review/`.

### Medium (explicit runtime/test limits that must remain in release claims)

7. **[M-1] CRL operational limits remain structural (not enforced by server/SDK runtimes).**
   - *Evidence:* Per `docs/CRL_OPERATIONS.md`, `scripts/publish_crl.py`, and `scripts/tests/test_crl_rollout.py`:
     - EMDA-DB does not fetch CRLs over the network or track CRL numbers in server or SDK runtimes; anti-rollback monotonicity is enforced only when operators use `scripts/publish_crl.py` (an out-of-band file copy or backup restore can still replay an older still-valid CRL).
     - Existing sessions, cached Harbor router routes, and single-request Python/Node/Rust `Client` instances retain prior trust/identity until recreated or restarted.
     - Harbor ingress reads `worker_crl` / `worker_issuer_crl` only at startup (`SIGHUP` reloads only the front-end listener, not worker trust or worker CRLs); updating worker trust or same-generation worker CRLs requires an ingress restart.
     - `release.yml` line 235 invokes `tls_identity_pilot.py` **without** `--router-volume`, so Harbor router readiness CRL checks on a private ext4 mount are not executed by the release workflow (contrary to `CRYPTO_QUALIFICATION.md` "Close now" item 1).
8. **[M-2] Trust-anchor lifetime enforcement can cause service interruption on unused expired overlap roots.**
   - *Evidence:* Verified in `scripts/tests/test_tls_management_rotation.py` (`test_running_gateway_stops_at_unused_overlap_expiry`) and `CRYPTO_QUALIFICATION.md`: the three PEM trust paths enforce the intersection of all configured CA lifetimes, including unused overlap roots. An expired unused overlap root causes a running management gateway or ingress startup to fail closed until operators remove it. Rust callers supplying prebuilt trust anchors must enforce deadlines themselves.
9. **[M-3] Wake latency and memory measurements cover in-process loopback sleep/wake only, not cold process/systemd startup or concurrent/production traffic.**
   - *Evidence:* `routes.json` uses `idle_timeout_ms: 250` (storage close/reopen inside a running process), not `--restart-worker` and not native systemd unit activation. All trials run serially on loopback (`1` client, `64 B` marker value, `16` samples × `2` runs = `32` samples per cell). Tail maxima reach `16.49 ms` (ordinary via Harbor ML-DSA-65 total) and `8.13 ms` (gateway ML-DSA-65 total), and `gateway.json` first-connection warm-up reaches `51.4–67.2 ms`. Peak RSS (`6.71–9.83 MiB`) reflects tiny synthetic fixtures, not loaded production stores or multi-tenant concurrency.
10. **[M-4] Unqualified cryptographic boundaries remain classical or local-pilot-only.**
    - *Evidence:*
      - All ML-DSA-65 tests use disposable local OpenSSL test CAs; no production/external PKI or public CA interoperability is demonstrated.
      - Management federation (`src/bin/emda_server/key_api/federation.rs`) pins `RS256` exclusively (no ML-DSA federation; no external IdP tested).
      - Release signing (`main-signers.json`) is classical ECDSA (`P-256`/`P-384`) via GitHub/Sigstore Fulcio + Rekor.
      - Economy stores and managed-checkpoint stores remain plaintext on the unlocked volume (relying on LUKS2 volume confidentiality); ordinary native store encryption does not cover economy or retained checkpoints.
      - Interrupted native restore in `luks2_project_volume.sh` (`ulimit -f 1` -> `SIGXFSZ`) covers staged writes only, not atomic rename publication faults or physical power loss; no full live old-key -> new-key service rotation drill on the candidate is recorded.

### Low / Informational

11. **[L-1] Non-Linux RC1 preview assets in `downloads.sha256` have separate provenance/qualification status.**
    - *Evidence:* `benchmarks/results/2026-12-21-rc1-review/README.md` records an open Intel macOS accessibility crash (`Exit 134`, `Target device architecture is nil` on Apple Paravirtual graphics) and notes that ARM64/macOS archives have no prior release upgrade baseline and are outside the `a63bc884` Linux x86-64 attestation.

## Coverage and Limits Summary by Technical Area

| Area | Locally Verified in `security-review/` | Verified in Repo Code/Scripts (`release.yml` / tests) | Remaining Gaps & Limits |
| --- | --- | --- | --- |
| **Provenance & signers** | `SHA256SUMS` (18/18 OK), `package.sha256` digest, DSSE PAE signature against embedded Fulcio leaf, Rekor payload hash & leaf cert match, classical ECDSA inventory (`P-256`/`P-384`). | `release.yml` attests exact tested archive + `SHA256SUMS`; tag publish job verifies tag ref + commit. | Unpublished `refs/heads/main` `workflow_dispatch` at `a63bc884`; `main` is 6 commits ahead; tarball/binary absent from `security-review/`; offline review cannot re-verify Fulcio/Rekor roots; no PQ release signature. |
| **Dependencies & runtime** | All 5 `inputs_sha256` match `a63bc884` & `HEAD`; `214` OSV queries (`0` matches on `2026-12-21T01:19Z`); `67` Linux crates recorded. | `dependency_review.py` enforces lockfile-to-package agreement and rejects partial OSV replies. | OSV snapshot is point-in-time and excludes vendored C/ASM (`aws-lc-sys`, `ring`), OS/TLS runtimes (`glibc`, OpenSSL, Python, Node, `systemd`, `cryptsetup`), toolchains, and CI images/actions. |
| **TLS downgrade refusal** | `chain-results.txt` shows negotiated `TLSv1.3 X25519MLKEM768 TLS_AES_256_GCM_SHA384` on `mldsa65` positive steps only (`REJECTED` lines omitted). | `tls_identity_pilot.py`, `tls_chain_rotation.py`, and `tls_management_rotation.py` assert `TLS_ALERT_HANDSHAKE_FAILURE` / `NO_SUITABLE_KEY_SHARE` / `NO_SHARED_CIPHER` on X25519-only and AES-128-only offers across direct, both Harbor legs, and management. | Full `50703397539` workflow log (including `REJECTED` lines) is absent from `security-review/`; `luks2_project_volume.sh` and repo `systemd_project_isolation.sh` set `require_hybrid_kex: False`; `strict-*.sh` do not assert group or downgrade refusal. |
| **CRLs & revocation** | `chain-results.txt` lines 4–5, 20–21 report Node & Rust chain CRL passes on direct and Harbor ingress (`mldsa65`). | `tls_identity_pilot.py` (`--worker-crl`) and `check_packaged_tls.py` (`test_crl_rollout`, `test_publish_crl`, `test_tls_management_rotation`, `test_tls_chain_rotation`) test leaf + intermediate revocation, stale/damaged/foreign CRLs, and local `publish_crl.py` anti-rollback. | Full workflow log for CRL negative cases is absent from `security-review/`; `--router-volume` is omitted in `release.yml`; no automatic CRL distribution, no runtime CRL anti-rollback, no revalidation of open sessions/cached routes; worker CRL updates require ingress restart. |
| **Certificate & key rotation** | `chain-results.txt` records 3-level ML-DSA-65 rotation, overlap, mismatched-key retention, and retirement across direct, Harbor ingress, Harbor worker, and management mTLS. | `tls_chain_rotation.py` and `tls_management_rotation.py` verify expired/broken chains, expired roots, empty/truncated client CA retention, and held-session semantics. | Private OpenSSL test issuers only; worker trust changes require ingress restart; existing connections keep prior identity; unused expired overlap roots halt running gateway/startup; federation is RS256-only with synthetic keys. |
| **Encrypted storage & restore** | `luks2.log` reports pass for ordinary, native encrypted (with `SIGXFSZ` staging interruption + cold wake), and economy LUKS2 restore on ARM64 `7bd9b035…`. | `luks2_project_volume.sh` checks wrong UUID, locked volume refusal, off-volume symlink/bind-mount refusal, wrong/missing keys, and zero plaintext/key leakage; `release.yml` runs `cross_host_restore.py` on x86-64. | `luks2.log` is ARM64-only from `090b6826` (`require_hybrid_kex: False`); x86-64 `cross_host_restore.py` output is absent from `security-review/`; economy remains plaintext on unlocked volume; publication rename and physical power-loss during restore untested; no live store-key rotation drill on candidate. |
| **Wake, memory & systemd isolation** | `summary.py` reproduces `summary.txt` exactly (`routes.json`, `gateway.json`); `strict-ordinary.log` and `strict-economy.log` report 4 pass lines each. | `tls_route_cost.py` and `tls_management_cost.py` interleave `P-256`/`ML-DSA-65` (`[P, M, M, P]`); `strict-*.sh` check distinct UIDs, mount-ns ACL isolation, read-only live credentials, cgroup `512 MiB`/`48` pids/`100%` CPU, reload, and restart. | `routes.json` measures in-process storage wake (`idle_timeout_ms: 250`) on loopback, not cold process/systemd startup or concurrent load; `strict-*.log` are identical and unattributed to binary/host/profile; systemd probes ran on ARM64 (`090b6826`), not x86-64, and use RSA-2048. |

## Dated Area Decisions (2026-12-21 — Automated Review Only)

These decisions record automated technical assessment only and do **not** grant independent external approval:

| Area | Automated Decision (2026-12-21) | Rationale / Conditions to Close |
| --- | --- | --- |
| 1. Provenance, signers & dependencies | **HOLD (Open)** | Bundle checksums and local DSSE signature match `a63bc884` (`refs/heads/main`), but build is unpublished and `main` (`0fc4149c`) has post-`a63bc884` packaging changes. Re-run on exact tag commit, verify against Sigstore roots, retain archive/binary with review record, refresh OSV, and document non-OSV runtime/vendored scope. |
| 2. Packaged TLS, downgrade, CRLs & rotation | **HOLD (Open)** | Scripts in `release.yml` have strong loopback coverage, but `security-review/` contains only 53 `PASSED` excerpt lines without `REJECTED` lines or `tls_identity_pilot.py` / `check_packaged_tls.py` logs, and `--router-volume` is not run in `release.yml`. Retain complete workflow logs, update `CRYPTO_QUALIFICATION.md`, and keep operational/issuer/classical limits explicit. |
| 3. Wake latency & memory measurements | **PASS WITH SCOPE LIMITS (Automated re-check only)** | `summary.py` reproduces `summary.txt` identically on matching `77efcefe`/`a63bc884` sources (`4a864e2f…`). Claims must stay bounded to single-client loopback in-process storage wake (excluding cold process/systemd startup, concurrent load, and `first_connection` warm-up). |
| 4. ARM64 build, LUKS2 restore & systemd isolation | **HOLD (Open)** | ARM64 `090b6826` drills passed as logged, but do not qualify the x86-64 candidate under native systemd or LUKS2; `strict-*.log` lack binary/host/profile attribution; `luks2_project_volume.sh` and repo `systemd_project_isolation.sh` disable `require_hybrid_kex`. Re-run on candidate with full attribution and reconcile repo `systemd_project_isolation.sh`. |
| 5. Overall `acceptance:cryptography` | **OPEN (Blocked)** | Requires closing `[B-1]`–`[B-3]` above, reconciling `CRYPTO_QUALIFICATION.md` with the exact final tag artifacts, and obtaining genuine independent human/external reviewer sign-off. |
