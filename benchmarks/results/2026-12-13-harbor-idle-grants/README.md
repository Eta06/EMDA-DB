# Harbor authorizes while the economy worker is stopped

Linux x86-64 on Atlas, revision 41ce2e16, Rust release build with
`server,packed-sql`, Python 3.15 with OpenSSL 3.5.10. The worker used an
ML-DSA-65 certificate. The client-facing ingress retained its RSA identity.
The server SHA-256 was
`a551b443d124f5b2d5867c6fa059eadc383f1f80468db952ae9fbf795d316ef7`.

- The worker stopped after 6.026 seconds with a five-second idle setting.
  The prior PID and cgroup disappeared. A scoped KV writer received
  `forbidden` for a mixed-access batch, document read, SQL read, status,
  usage, wake and reclaim. After each response the unit remained inactive
  with no matching process or cgroup.
- Eight simultaneous authorized status calls all returned open in
  126.2–130.1 ms with one new observed PID and invocation ID. No busy
  responses. The [unit journal](unit.log) shows only the initial start
  and the authorized wake. The inactive unit reported a zero start
  timestamp, so that field alone cannot exclude a transient process.
- The [report](report.json) records 8,206 acknowledged KV writes,
  no refusals or unknown outcomes in those writes, exact verification
  of all 4,103 keys, and same-name SQL, document and KV checks before
  reclaim, after reclaim and after wake. No OOM events. Worker cgroup
  peaks were 5.34 and 3.72 MiB under a 64 MiB cap with no swap.

This single-project check uses an ext4 loop mount. Ingress and the router
remain running. It does not qualify whole-host memory or power loss.
An initial setup failed at startup with permission denied under a 0711
scratch parent. The successful run used a fresh directory under a 0755
parent with worker keys and data private. Both units, mounts, test keys,
disk images and the temporary build were removed.

On a disposable host with systemd, cgroup v2 and loop devices, follow the
[worker setup](../2026-12-13-harbor-worker-limits/) and run as root.
The harness installs a temporary unit and reloads the manager.

    python3.15 scripts/benchmarks/economy_harbor_acceptance.py \
      --binary "$BINARY" --sdk "$PWD/sdk/python" --deploy "$PWD/deploy/harbor" \
      --root "$EMPTY_FIXTURE" --sessions --worker-identity mldsa65 \
      --auto-idle-seconds 5 --clients 8 --keys 4103

Harness SHA-256: `a5b8b03c2f1e9c62762302c25239a00cbec27be6504b80898c5e4f69598ed6a0`.
