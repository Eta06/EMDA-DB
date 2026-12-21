# Versioning and releases

The package version in `Cargo.toml` is the source of truth for the software version. The project follows [Semantic Versioning](https://semver.org/) with the policy below. Versions describe released software; Git commits by themselves do not constitute releases.

## Version numbers

- **Before 1.0:** `0.MINOR.0` may add features or introduce breaking changes; `0.MINOR.PATCH` is reserved for backward-compatible fixes. A change to the on-disk format that requires migration is breaking and must be called out explicitly.
- **From 1.0 onward:** `MAJOR` indicates incompatible public API or storage-format changes, `MINOR` adds backward-compatible functionality, and `PATCH` contains backward-compatible fixes.
- Prereleases such as `0.2.0-rc.1` are supported and published as GitHub prereleases. The release workflow does not accept build metadata (`+...`) in tags.
- Security fixes are identified in the changelog; do not disclose unfixed vulnerabilities in public release notes.

## 1.0 compatibility decisions

Keep exhaustive matching and public struct literals available wherever
the 1.0 API permits them. Adding a variant to an exhaustive public enum,
adding a field to a publicly constructible struct or making either type
non-exhaustive requires a major version. Apply the same rule to optional
features when enabled. Review the [consumer tests](../tests/public_consumer.rs)
alongside the public API diff before each release.

For supported 1.x configurations, preserve the ability to reopen existing
1.x stores and restore their backups, including document schemas, SQL
catalogs, index state, managed selections and referenced checkpoints.
A required offline migration is a breaking change. This commitment covers
engine operations on complete stores, not parsing internal files directly
or opening newer writes with older engines. These guarantees start with stable 1.0.0.
The pre-1.0 policies below apply to 0.x and to 1.0.0 prereleases,
including `1.0.0-rc.1`. The [compatibility matrix](COMPATIBILITY.md)
records the frozen RC1 baseline and its tested boundaries.

## Independent compatibility boundaries

The software version is **not** the same as the log format, public API, network protocol, or SDK capabilities. The bundled SDK sources currently share the package version. Changes to those contracts are described separately.

| Format | Records / witness | Compatibility |
| --- | --- | --- |
| Legacy | Unwrapped `DB01`; no witness | Nonempty logs support read/write; complete-boundary loss can go undetected. Existing zero-byte logs require explicit verification and upgrade. |
| V2 | 28-byte `EMDALOG2` identity header; changing `commit.state` boundary | Current creation format on macOS and fallback on unsupported Linux filesystems; read/write supported with two ordered syncs. On local macOS APFS/HFS+ volumes (`fstatfs` `MNT_LOCAL`) reporting `VOL_CAP_INT_BARRIERFSYNC` via `fgetattrlist` where `records.log` and `commit.state` share `st_dev`, `records.log` uses `F_BARRIERFSYNC` (retrying `EINTR`, falling back strictly to `F_FULLFSYNC` on `ENOTSUP`/`EOPNOTSUPP`/`EINVAL`/`ENOTTY`, and propagating all other errors such as `EIO` without updating the witness) followed by mandatory strict `F_FULLFSYNC` on `commit.state` (retrying `EINTR` only, never silently degrading to plain `fsync(2)`); all other volumes and cross-device setups keep two full syncs. Enabling V3 on macOS was considered and deferred because Apple does not explicitly document power-loss persistence of APFS xattrs under `F_FULLFSYNC`, it would change every new macOS store's format, and APFS profiling showed nearly identical latency to V2 barrier-ordered sync. |
| V3 | 28-byte `EMDALOG3` identity header; changing `user.db.commit.v3` xattr on `records.log`; immutable `commit.state` anchor at offset 28 | Current creation format on Linux with supported user xattrs; one full inode `fsync` covers data and metadata. |

Both witness encodings retain the 36-byte `EMDAWIT2` envelope: magic, 16-byte identity, little-endian 64-bit boundary, and CRC32. Single-key records use `DB01`. Atomic write batches use a checksummed `DB02` record containing ordered, independently checksummed `DB01` mutations. Batch writes require a witnessed V2 or V3 store; upgrade legacy stores first. **Older revisions that do not support `DB02` cannot reopen logs containing batches.** V2/V3 headers do not imply that old readers understand every record version. Retain a verified backup and reviewed software revision before using batches; no automatic downgrade exists. New-store creation falls back to V2 only for unsupported xattrs; an existing V3 store with missing or unsupported metadata fails closed. V3 restore requires a filesystem supporting those metadata operations. Ordinary copies of a V3 directory must preserve its xattrs, log bytes, and identity anchor; the engine backup/restore API recreates and verifies the required metadata instead.

`Store::upgrade_format(destination)` creates a verified, synchronized copy from any supported format into the current creation format at a new path. It preserves the source, log order, and existing destinations. `Store::upgrade_legacy` uses that path but accepts only unwrapped legacy sources. Upgrades cannot detect prior loss that the source format could not detect. V2 stores are never silently rewritten during opening. Older engines cannot read V3, and there is no automatic downgrade or stable format promise. Unknown or invalid markers are rejected. Persistent legacy, V2 and [V3 fixtures](../tests/fixtures/README.md), plus migration, backup/restore, corruption and crash-state tests, cover selected supported paths. The V3 fixture's metadata witness must be restored as a Linux xattr; those fixture checks do not establish compatibility with future formats.

An existing zero-byte unwitnessed log no longer opens implicitly: it is indistinguishable from an interrupted initialization or lost contents. After independently verifying that it is meant to be an empty legacy store, `Store::upgrade_empty_legacy(source, destination)` creates a witnessed copy at a new path. It cannot reconstruct lost data and may create a source lock file. A validated backup whose legacy log is zero bytes restores as a newly identified empty V3 store on a supported filesystem, or V2 on the existing unsupported-xattr fallback. This is an intentional restored-format change; nonempty legacy backups retain their legacy format.

Standard explicit index checkpoints use a separate `EMDAIDX1` file with a record-codec version, witnessed log boundary, historical live-key peak, ordered key/offset entries, log-prefix SHA-256 and file SHA-256. Future writers must increment the checkpoint record-codec version when adding a log record version older checkpoint readers cannot interpret. `checkpoint_to` returns the expected file digest; store it in trusted metadata separately from the checkpoint and provide it when reopening. Checksums are not authentication when an attacker can replace both file and expected digest. Checkpoints are unencrypted derived data, not backups, and can be discarded in favor of full-log replay. Historical peak and optional per-open limits still apply during checkpoint recovery. No stable checkpoint compatibility or automatic migration is promised before release.

Managed checkpoint selection without delta runs uses a separate `EMDASEL1` file, `checkpoint.selection`, containing a bounded absolute path, the expected checkpoint digest and a SHA-256 checksum. Unknown versions and corrupt files fail closed. This checksum is not authentication: protect the selection and its store directory as trusted metadata separately from checkpoint contents. It is not included in a full-log backup; restoration creates an ordinary store and requires a fresh selection. Checkpoint paths must remain available. Older engine revisions and the ordinary `Store` do not enforce managed selection, so they can leave its suffix beyond managed recovery limits. There is no stable selection-format compatibility or automatic migration promise.

Automatic checkpointing adds an engine-owned `.emda-auto-checkpoints-v1` directory containing a versioned on/off ownership marker and two checkpoint slots. The managed selection continues to use `EMDASEL1`; the log format is unchanged. Older revisions do not enforce the automatic directory or maintain its slots. The directory and selection are trusted metadata, and there is no stable compatibility, downgrade or automatic migration promise. Full-log backups do not include these derived files.

### Economy and protocol compatibility

| Boundary | Current encoding | Reader and rollback considerations |
| --- | --- | --- |
| Economy base | `EMDAIDX1` by default, opt-in `EMDAIDX2` for inline values | Bit 31 in the V2 value length indicates embedded bytes (at most 1,024). The default inline writer threshold is 64 bytes. Readers accept all legal lengths independently of their writer setting. Readers still need the log. Rebuild or reclaim with inline writing off and verify the resulting format before using a V1-only reader. Changing the flag does not rewrite an existing base. |
| Managed selection | `EMDASEL1` without runs, `EMDASEL2` with runs | V2 binds the log identity and ordered delta chain. Use a delta-aware reader. Folding the entire chain produces V1 only if no newer runs remain. Both versions use absolute paths. |
| Delta run | `EMDADLT2` | Holds changed keys and tombstones for one contiguous range of the log. Never drop a run or edit the selection manually to force a downgrade. |
| TLS request and response | Protocol 1, four-byte big-endian length followed by up to 256 KiB of JSON | The limit applies to the complete encoded envelope. Optional ALPN `emda-session-v1` allows up to 8,192 sequential requests. A protocol number alone cannot establish operation support. |

The [SDK compatibility drill](UPGRADE_DRILL.md#sdk-pairings) tests both
ingress and worker revisions. Deploy all servers before clients start
using new operations. Compare-by-value checks the current bytes and
cannot detect a change that has already been undone. Follow the
[rollback checklist](OPERATIONS.md#cutover-and-rollback) for acknowledged
writes. Verified derived files and a witnessed log together describe the
live store. Keep trusted backups separately.

### Client compatibility fixtures

The [SDK signature baseline](../scripts/tests/fixtures/sdk_api_v08.json)
comes from the 0.8.0 candidate at `86ae79ad` and also matches v0.9.0.
The [candidate additions](../scripts/tests/fixtures/sdk_api_rc.json)
at `107391db` cover bulk reads, atomic writes and both Python CRL options. The
[wire baseline](../scripts/tests/fixtures/sdk_wire_v07.json) captures
protocol 1 requests from the 0.7.0 clients. The
[0.8 supplement](../scripts/tests/fixtures/sdk_wire_v08.json) contains
constructed examples of conditional edits, SQL and administration.
The [candidate examples](../scripts/tests/fixtures/sdk_wire_rc.json) cover
bulk reads, atomic writes and explicit wake. Their commit identifies
`b4f5d6e2`, the revision that added the atomic write example to the set.
The Rust tests check request parsing and response encoding for these
independent examples. Python and Node also replay all three fixtures through
their request encoders and response decoders. SQL defaults to an empty
parameter list when omitted. These checks do not execute operations
against live data. With Node 24 on PATH, run the offline checks below.

```sh
python3 -m unittest -v scripts.tests.test_sdk_api_contract scripts.tests.test_sdk_wire_compat scripts.tests.test_sdk_frame_parity
cargo test --locked --features server --bin emda-server protocol::wire_tests
```

The signature check covers Python call shapes, named defaults, exported
constants, and Node method names and arity. JavaScript arity stops at the
first default parameter. Keep live TLS checks for behavior, parameter
types and options. Review additions separately and preserve earlier
fixtures when intentionally changing the contract. The old wire check
also verifies that a rejected conditional edit is never retried as an
unconditional write.

## Recording changes

Add user-relevant changes to `CHANGELOG.md` under `Unreleased` when making them. Place each entry under a level-three category heading. The release validator recognizes `Added`, `Changed`, `Deprecated`, `Removed`, `Fixed`, `Security`, and `Limitations`. Describe behavior and migration requirements, not only internal commit names. Keep README status and compatibility information current.

Use focused Git commits to track unreleased changes. Record the exact tested
revision in validation and benchmark reports, along with commands and raw
results when available. Preserve dated README and handoff claims as historical
evidence and label their scope when newer work changes the current status.
Publish coherent, validated batches to the integration target. Reserve software
version changes and release tags for intentional releases.

## Preparing and publishing a release

The package is experimental. The [release list](https://github.com/Eta06/EMDA-DB/releases)
shows published versions. To prepare a release:

### Qualifying an unpublished 1.0 candidate

Prepare the numbered RC metadata and dated notes as in steps 1–4 below.
Use `python3 scripts/check_versions.py --qualification` during preparation.
For a numbered 1.0 RC this checks all six marker definitions and version
agreement while allowing evidence collection to continue. After the six
main push workflows pass on the pinned commit, dispatch the release workflow
on main. This path builds, tests and attests the Linux assets without
creating a tag or a GitHub release. Dispatch recovery fuzzing separately.

```sh
set -eu
repo=Eta06/EMDA-DB
sha=$(git rev-parse HEAD)
tag=v1.0.0-rc.1
python3 scripts/check_versions.py --qualification
python3 scripts/release_notes.py --tag "$tag"
gh workflow run release.yml --repo "$repo" --ref main -f candidate_tag="$tag"
gh workflow run fuzz.yml --repo "$repo" --ref main
```

Record both run IDs. If main advanced, discard evidence from a different
commit. On Linux, set `run` to the Release run ID and `fuzz` to the recovery
fuzzing run ID. In the same checkout and shell, verify both outcomes and
the downloaded assets before testing.

```sh
for id in "$run" "$fuzz"; do
  test "$(gh run view "$id" --repo "$repo" --json headSha,conclusion,event --jq '[.headSha,.conclusion,.event]|join(" ")')" = "$sha success workflow_dispatch"
done
dir=$(mktemp -d)
gh run download "$run" --repo "$repo" -n linux-x86_64-release -D "$dir"
archive="emda-db-${tag#v}-x86_64-unknown-linux-gnu.tar.gz"
for asset in "$archive" SHA256SUMS; do
  gh attestation verify "$dir/$asset" --repo "$repo" \
    --signer-workflow "$repo/.github/workflows/release.yml" \
    --source-ref refs/heads/main --source-digest "$sha" \
    --signer-digest "$sha" --deny-self-hosted-runners \
    --predicate-type https://slsa.dev/provenance/v1
done
(cd "$dir" && sha256sum -c SHA256SUMS)
python3 scripts/package_linux_release.py verify --tag "$tag" --commit "$sha" \
  --source-date-epoch "$(git log -1 --format=%ct "$sha")" --directory "$dir"
tar -xOf "$dir/$archive" "${archive%.tar.gz}/bin/emda-server" > "$dir/emda-server"
sha256sum "$dir/$archive" "$dir/emda-server"
```

Record the archive and executable hashes separately in the
[qualification record](RC_CHECKLIST.md). Closing the checklist changes the
commit embedded in the package. Recheck the new commit and provenance,
repeat archive checks on rebuilt packages and repeat affected runtime
checks whenever executable bytes change. Keep main and tag attestations
separate. Only tag provenance qualifies a published release.

### Publishing

Before tagging a 1.0.0 release candidate or the final release, run
`python3 scripts/check_versions.py --check-1-0`. The normal metadata
check in the release workflow applies the same check automatically
to 1.0.0 and its RC tags. The [release plan](RELEASE_PLAN.md) must have
no open items. Preserve all six acceptance markers, including the
[cryptography review](PROJECT_ISOLATION.md#post-quantum-migration-checks).
Close each item only after reviewing the linked evidence for the target
platforms and recording any remaining limitations. This check detects
missing markers or incomplete tasks. It cannot validate the experiments
or replace the final review of [release risks](RELEASE_RISKS.md).

1. Choose the version using the policy above. Update `Cargo.toml`, `sdk/python/pyproject.toml` and `sdk/node/package.json` together. Refresh the `database-engine` entry in both `Cargo.lock` and `fuzz/Cargo.lock`. The release workflow builds both manifests with `--locked`. Set `CFBundleShortVersionString` in `apps/lens/Info.plist` to the numeric version. For a prerelease such as `0.9.0-rc.1`, use `0.9.0` in Lens and the full version in both SDK manifests and lockfiles. Lens’s build number and the Harbor web package version are independent.
2. Move the relevant `Unreleased` entries into a heading such as `## [0.1.0] - 2026-11-03`. Keep the category headings, include at least one bullet under a supported category, use the actual release preparation date and leave a new empty `Unreleased` section for subsequent work.
3. Update the README, document compatibility and migration limits, and run the checks listed in `CONTRIBUTING.md`, then run `python3 scripts/check_versions.py` and `python3 scripts/release_notes.py --tag vX.Y.Z` with the intended tag. Both commands work offline with Python 3.11 or later.
4. Commit and push the release preparation to main. Wait for all six
   required main push workflows on that exact commit. Run the following
   check in the release checkout. A missing, pending, skipped, cancelled
   or failed check blocks tagging.

   ```sh
   set -eu
   sha=$(git rev-parse HEAD)
   repo=Eta06/EMDA-DB
   gh api "repos/$repo/actions/runs?event=push&branch=main&head_sha=$sha&per_page=100" |
     python3 scripts/check_release_ci.py "$sha" "$repo"
   ```

   Create and push the matching annotated tag on that verified commit only
   when ready to publish. Recheck if the release commit changes.
5. The release workflow validates the tag, package version, dated nonempty changelog section, and checks; it then creates a GitHub Release containing those notes. A tag with a prerelease suffix is marked as a prerelease. Existing releases are not overwritten.

Starting with 0.6.0, the workflow also publishes a [Linux x86_64 server archive](LINUX_RELEASE.md) and SHA-256 checksums. It verifies the unpacked binary over TLS before upload and checks the downloaded artifact before publication. Build other targets and SDKs from the source archive. Inspect failed workflows before reporting publication. Keep published tags immutable.

## Experimental document format

### Portable collection archives

Version 1 is a UTF-8 JSON object with `version: 1`, `schema`, `indexes`
and `documents`. Each document record contains an `id` and a JSON
`document` object. IDs are strictly increasing in UTF-8 byte order.
Schema rules and index definitions use the declared document model's
JSON names and value types. The destination name is supplied at import.
The reader rejects duplicate or unknown archive fields and unsupported
versions. A fixed version 1 fixture is checked on macOS and Linux.

Archive version 2 uses the same envelope and requires a schema containing
at least one `IntegerRange` or `StringBytes` field type. These types encode
as a JSON object named for the variant, containing its `min` and `max`
bounds. A version 1 archive with either type is rejected. Collections
with only the original field types keep exporting version 1. Use a
reader that understands the bounded schema to import version 2.

The archive version is independent of log and collection metadata versions.
For a compatible migration, open the source using a revision that supports
its current log and metadata, complete pending maintenance, then export and
import into a fresh collection with a reader that supports that archive
version. A format or semantic change that prevents the reader from preserving
the logical collection requires a new archive version and a documented
conversion path. Keep the original source and any independent backups
through validation of the imported collection. The experimental release
offers no automatic downgrade or cross-engine wire compatibility.

### Stored document metadata

Persisted named-index seek positions use the `EMDAIC01` cursor encoding. It
contains the magic, the SHA-256 of that magic followed by the compact JSON
pair of collection name and index definition, the encoded index key, and a
little-endian CRC-32 over all preceding bytes. The format accepts 45 through
1,068 bytes and rejects unknown versions. Changes to the scope serialization
or index key encoding require a cursor version decision. Cursor payloads are
separate from the database files and do not change the stored document format.

The document interface reserves a versioned byte-key namespace and stores versioned collection metadata, JSON objects, and secondary index keys in the ordinary log. Its atomic transactions emit DB02 records, so revisions that cannot read DB02 cannot reopen logs containing document commits. Unknown collection metadata versions and fields are rejected on access. Older engines that can read the log do not protect or maintain document indexes and can corrupt the document model through raw writes. Before stable 1.0.0, the experimental document format may change between releases. Back up data and use the same revision for recovery. See [document namespace and semantics](DOCUMENT_MODEL.md).

The two bounded field types extend the schema inside existing metadata
versions. Readers that predate these variants reject a collection
containing one in either its active or pending schema. Activating these
rules requires a document reader that supports them. Exhaustive Rust
matches on `FieldType` need arms for the two new variants.

Incremental document index build/drop or schema migration permanently upgrades the affected collection metadata to version 2. It stores durable maintenance jobs and cursors in DB02 transactions, atomically with associated index changes. Starting incremental collection deletion writes a version 3 metadata marker. A checkpoint-backed step that returns a full page atomically upgrades the marker to version 4 and writes a separate reserved cursor key with the deleted keys. The final step checks all namespaces, then removes the cursor and metadata atomically. Readers from before version 4 reject that marked collection; current readers can resume version 3 jobs without a cursor. Current document readers accept versions 1 and 2 and valid marked versions 3 and 4; older readers reject versions they do not support and must not write the affected collection. Completed index and schema jobs are removed, but their metadata version stays at 2. Raw key/value APIs and older engines can still bypass document invariants and are not a safe downgrade path.
