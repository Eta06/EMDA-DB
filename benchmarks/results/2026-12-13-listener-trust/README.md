# Listener trust overlap and packaged TLS checks

The staged listener accepted a bundle containing a working ML-DSA-65
root and an unrelated expired root on macOS with the preflight at
`c4bff1cb`. Both root orders passed. A handshake uses only one path.

The [regression](../../../scripts/tests/test_tls_chain_rotation.py)
first proves a valid handshake. It then requires the staged listener
check to reject both orders and a not-yet-valid alternate root. Even a
successful earlier bundle must produce no success output on failure.
The check uses the CA certificates loaded into the actual client context.

The [gate](../../../scripts/check_packaged_tls.py) ran all 45 tests
without skips on each host, using the scripts in this revision.
The live revocation and startup tests use the specified server.
The overlap regression itself uses memory BIOs and disposable certificates.

- [Linux x86-64](linux.log) used the [unsigned c07758c6 package](../2026-12-13-installed-upgrade/)
  in the release workflow's isolated Python image, two CPUs and 512 MiB
  without swap. The log includes hashes of the extracted executable and
  changed test and preflight scripts. The archive and internal checksums passed.
- [macOS arm64](macos.log) used Python 3.15.2, OpenSSL 4.1.0 and the
  development server SHA-256
  `febe8ae9ddcffc9d872a8fe5b6391680debf4b8d0479b1c2f20b3a11726ff58f`.

From the repository root with EMDA_SERVER pointing to the extracted binary:

```sh
EMDA_SERVER="$EMDA_SERVER" python3.15 -B -W error -m scripts.check_packaged_tls
```

This change affects operator preflight, including optional listener
checks during local CRL publication. The [Rust runtime behavior](../2026-12-13-package-rotation/)
is unchanged. Keep the separate PEM and renewal margin checks, remove
retired trust explicitly and test fresh connections after deployment.
The complete signed release and independent review are still outstanding.
