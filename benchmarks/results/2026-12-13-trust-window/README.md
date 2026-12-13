# PEM root lifetime at 37f963fc

Loopback debug builds on Linux x86-64 and macOS arm64. Both [Linux](linux.log)
and [macOS](macos.log) passed 50 TLS tests without skips and the three live
probes. Logs include server SHA-256 and client versions. The Mac server path
was shortened. The [previous package](../2026-12-13-package-rotation/)
accepted expired configured roots on the Rust paths.

* The Rust PEM client refused the expired root before connecting, both
  directly and with ingress as its target. Node and Python refused the
  expired root during verification. Current roots with the same keys worked.
* Harbor refused to start with expired worker trust. Restarting with the
  current CA restored both reads and writes.
* Management rejected expired client CA updates and retained both previous
  identities. A separate test started a gateway with a valid client CA and
  a second unused CA expiring within five seconds. After a successful list,
  the gateway closed a new connection after expiry. Reloading only the valid
  CA restored the list in the same process. No host clock was changed.

To repeat, place Node 24.19.0 at ./node in a disposable checkout of
37f963fc and run `sh linux.sh` using the [recorded commands](linux.sh).
The Linux test container had only loopback and a read-only source mount.
The Mac used the same build features and probe arguments with local paths,
Python 3.15.2, OpenSSL 4.1.0 and Node 24.19.0. The 50-test suite and the
three probes ran separately on Mac.

Only management exercised wall-clock expiry in a running process. Prebuilt
Rust root stores lack date information. Existing sessions, systemd rollout,
external PKI and signed candidate binaries require separate review.
