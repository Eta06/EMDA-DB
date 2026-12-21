<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/emda-db-dark.svg">
    <img src="assets/brand/emda-db.svg" width="342" alt="EMDA-DB">
  </picture>
</h1>

[![CI](https://github.com/Eta06/EMDA-DB/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Eta06/EMDA-DB/actions/workflows/ci.yml)
[![License: EMDA-DB 1.0](https://img.shields.io/badge/License-EMDA--DB%201.0-blue.svg)](LICENSE)
[![Latest release v0.9.0](https://img.shields.io/badge/release-v0.9.0-blue.svg)](https://github.com/Eta06/EMDA-DB/releases/tag/v0.9.0)
[![MSRV 1.85](https://img.shields.io/badge/rust-1.85%2B-informational.svg)](Cargo.toml)

EMDA-DB is a Rust database for Linux and macOS. Store ordered key-value
pairs, index JSON documents and run a [subset of SQL](docs/SQL_SUBSET.md)
in one engine. Embed it in a Rust application or run a standalone TLS server.

**[Download v0.9.0](https://github.com/Eta06/EMDA-DB/releases/tag/v0.9.0)** ·
[Quick start](#quick-start) · [Documentation](docs/README.md) ·
[Benchmarks](#benchmarks) · [Changelog](CHANGELOG.md)

> [!IMPORTANT]
> **Latest release — v0.9.0.** The Linux x86-64 download includes a server
> binary. Verify the archive and checksums before installing.
>
> **Development branch — 1.0.0-rc.1.** This candidate is under
> [review](docs/RC_CHECKLIST.md) and has not been published.
> APIs and file formats may change before stable 1.0.

[Native test builds](docs/PLATFORM_BUILDS.md) cover Linux x86-64, Linux ARM64,
Apple silicon and Intel Macs. The [build workflow](https://github.com/Eta06/EMDA-DB/actions/workflows/platforms.yml)
produces separate test archives. Only the Linux x86-64 server is available
on the v0.9.0 release page.

## Quick start

### Run the server on Linux

On Ubuntu 24.04 x86-64, download the two release assets into an empty
directory using the GitHub CLI.

```sh
mkdir emda-0.9.0 && cd emda-0.9.0
gh release download v0.9.0 --repo Eta06/EMDA-DB \
  --pattern 'emda-db-0.9.0-x86_64-unknown-linux-gnu.tar.gz' --pattern SHA256SUMS
```

Follow the [v0.9.0 verification and installation steps](https://github.com/Eta06/EMDA-DB/blob/v0.9.0/docs/LINUX_RELEASE.md#verify-and-install),
then [configure TLS and your first project](https://github.com/Eta06/EMDA-DB/blob/v0.9.0/docs/SELF_HOSTED_SERVER.md).
Use the same release for your client and server.

### Embed in Rust

Clone the release next to your application. Building the library requires
Rust 1.85 or newer. Tests and benchmarks require Rust 1.89 or newer.

```sh
git clone --branch v0.9.0 --depth 1 https://github.com/Eta06/EMDA-DB.git
```

Add the local crate to your application's `Cargo.toml`.

```toml
[dependencies]
database-engine = { path = "../EMDA-DB" }
```

Write a value and read it back from a directory in the working folder.

```rust
use database_engine::Store;

fn main() -> std::io::Result<()> {
    let store = Store::open("./example-data")?;
    store.put(b"greeting", b"hello")?;
    assert_eq!(store.get(b"greeting")?.as_deref(), Some(b"hello".as_slice()));
    Ok(())
}
```

## Choose a deployment

| Deployment | Data models | Storage |
| --- | --- | --- |
| [Embedded Rust](docs/ARCHITECTURE.md) | KV, [documents](docs/DOCUMENT_MODEL.md), [SQL](docs/SQL_SUBSET.md) | Your application opens a local store. |
| [Ordinary server](docs/SELF_HOSTED_SERVER.md) | KV, documents and SQL | Separate data and SQL stores, with optional native encryption. |
| [Economy server](deploy/harbor/README.md#economy-documents) | KV with opt-in documents and [bounded SQL](deploy/harbor/README.md#economy-sql) | A disk-backed index and one shared data quota. Use an encrypted volume for protection at rest. |

See the [compatibility matrix](docs/COMPATIBILITY.md) for feature combinations
and fixed KV shard restrictions. Review [upgrade and rollback](docs/UPGRADE_DRILL.md)
before opening existing data with a newer server.

## Clients and tools

- [Python](sdk/python/README.md) and [Node.js](sdk/node/README.md) provide
  client examples and connection settings.
- [Lens for macOS](apps/lens/README.md) lets you browse keys, edit documents
  and run parameterized SQL. Build the app locally from source.
- [Harbor Web](apps/harbor/README.md) compares usage snapshots offline.
  Its local operator process adds live status, wake and reclaim controls.
- [Harbor deployment](deploy/harbor/README.md) covers worker configuration,
  [scale-to-zero](docs/SCALE_TO_ZERO.md) and [project isolation](docs/PROJECT_ISOLATION.md).

## Benchmarks

Start with the [benchmark catalog](docs/BENCHMARKS.md) and
[comparison method](docs/COMPARISON_METHOD.md). Each report identifies
its workload, hardware and memory limits.

- [KV under mixed load](benchmarks/results/2026-12-12-kv-mixed)
- [KV, documents and SQL under a 64 MiB limit](benchmarks/results/2026-12-12-economy-sql-64m)
- [Scan performance before and after reclaim](benchmarks/results/2026-12-12-scan-locality)
- [Archived comparison tables and milestone notes](https://github.com/Eta06/EMDA-DB/blob/a63bc884791d87755f83cdcade97c06bb9b0c0c5/README.md#milestones)

## Durability evidence

The [failure matrix](docs/FOUNDATION_FAILURE_MATRIX.md) maps crash,
corruption and disk failure tests to their limits. The [power-loss
procedure](docs/DURABILITY_OBSERVER.md) describes how to verify acknowledged
writes from a separate machine. For deployment decisions, check the
[open risks](docs/RELEASE_RISKS.md) and [operations guide](docs/OPERATIONS.md).

[Contributing](CONTRIBUTING.md) · [Release plan](docs/RELEASE_PLAN.md) ·
[Versioning policy](docs/VERSIONING.md) · [Maintainer handoff](docs/MAINTAINER_HANDOFF.md)

## License

EMDA-DB and its Node.js and Python clients use the source-available
[EMDA-DB License 1.0](LICENSE). It retains the patent grant, patent litigation
clause and redistribution requirements of Apache 2.0, with an additional
restriction in Section 10. Anthropic and the related parties defined there
receive no rights under this license. Independent users may choose their own
tools for their own purposes as described in Section 10(d).

Earlier revisions distributed under Apache-2.0 or MITNC-1.0 retain their
original terms. See [NOTICE](NOTICE) for attribution and third-party notices.
