# EMDA-DB for Linux x86_64

This document ships as `README.md` inside
`emda-db-<version>-x86_64-unknown-linux-gnu.tar.gz`. EMDA-DB is experimental
before 1.0; its Rust API and disk formats can change.

## Contents

| Path | Purpose |
| --- | --- |
| `bin/emda-server` | Network service and operator commands, built with the `server` and `packed-sql` features |
| `LICENSE`, `NOTICE` | EMDA-DB license and attribution |
| `THIRD_PARTY_LICENSES.txt` | License texts of the Rust crates in the dependency graph, including AWS-LC |
| `BUILD-INFO.json` | Version, source commit, target, features and binary SHA-256 |
| `SHA256SUMS` | Checksums of the files in this archive |

The binary also contains the Rust standard library (MIT or Apache-2.0).

## Requirements

The binary is built on Ubuntu 24.04 for x86_64 and links dynamically against
glibc. Older distributions, musl-based systems such as Alpine, and other
architectures are not supported by this archive. Build from source there.

## Verify and install

Download the archive and the release's `SHA256SUMS` into one directory, then
check the archive, unpack it and check its contents. Set `version` to the
release you downloaded, without the leading `v`.

```sh
version=X.Y.Z
package="emda-db-$version-x86_64-unknown-linux-gnu"
sha256sum -c SHA256SUMS
tar -xzf "$package.tar.gz"
(cd "$package" && sha256sum -c SHA256SUMS)
"$package/bin/emda-server" --version
cat "$package/BUILD-INFO.json"
sudo install -m 0755 "$package/bin/emda-server" /usr/local/bin/emda-server
```

The checksums detect damaged or mismatched downloads. They are not a signature
and do not prove who produced the files.

## Run and operate

`emda-server <config.json>` starts the service and requires TLS. Operator work
uses subcommands of the same binary, for example:

```sh
emda-server keys ./server.json list example
emda-server encrypted-backup ./data ./data.emda-encrypted ./backup.key
emda-server encrypted-restore ./data.emda-encrypted ./restored-data ./backup.key
```

Configuration, credentials, systemd deployment and every operator command are
described in
[Self-hosted server](https://github.com/Eta06/EMDA-DB/blob/main/docs/SELF_HOSTED_SERVER.md).
Read the copy at the commit named in `BUILD-INFO.json` if `main` has moved on.
Systemd unit files are in the repository's `deploy/systemd` directory and are
not part of this archive.

## How the archive is produced

The release workflow's stable job runs the release checks, builds the server,
and calls `scripts/package_linux_release.py build`. Before upload, it unpacks
the server and tests it over TLS, including eight Harbor projects with
separate workers in a loopback-only container. The drill injects lost claim
replies and worker process loss. A local provider substitutes for physical
volume fencing. The publish job downloads
that artifact and runs `verify` against its own checkout of the tag before it
creates the GitHub release. It does not execute the binary. An existing
release is left unchanged, so assets are not added to or replaced on it.

Packaging is deterministic: the same binary, license files, commit and Python
version give the same archive bytes. This does not claim that compiling the
same commit twice gives an identical binary.
