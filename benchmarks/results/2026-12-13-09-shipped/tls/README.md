# TLS qualification on 0.9.0

The [published Linux server](../README.md) ran on Atlas x86_64 in a
loopback-only container. The [Linux output](linux.log) records Python 3.15.3
with OpenSSL 3.5.10. The [Mac output](macos.log) covers a local release
build of the same tag with Python, Node and the Rust client. The temporary
Mac build path was removed from the log.

For each of P-256 and ML-DSA-65 with private test roots, the direct
listener, ingress and mutual TLS management gateway refused X25519 alone
and refused AES-128 alone. In the other direction the actual ingress
contacted a restricted test worker through a local relay. The worker saw
NO_SUITABLE_KEY_SHARE or NO_SHARED_CIPHER, respectively. The client
observed unavailable. The real worker kept the original marker after restart.

The first Linux attempt stopped on an OpenSSL 3.5 alert name. Another
attempt encountered a reset while sending application bytes to a gateway
that was rejecting client authentication. The updated probe maps only the
three observed alert aliases and waits for the expected alert before
sending any application data on negative mTLS trials. EOF, reset, timeout,
unexpected data or a different alert fail the trial. The server binary
was unchanged. Run this revision's probe against the extracted binary:

```sh
EMDA_SERVER=/server python3.15 -B scripts/benchmarks/tls_identity_pilot.py \
  --openssl /usr/bin/openssl --management --harbor --require-ml-dsa
```

The Mac run used Homebrew OpenSSL 4 and added
`--node node --rust-client target/debug/examples/tls_identity_client`.
The Linux run continued with the [eight-project transfer drill](transfer.json)
in the same container, with 512 MiB, two CPUs and no swap. Its cgroup
peak may include earlier processes in the container. Other containers
were running endurance tests on the host. This was a functional check.

The probe uses a local relay and ephemeral issuers. It does not establish
external CA support, server certificate revocation, physical volume
fencing or quantum resistance of signing and federation infrastructure.
