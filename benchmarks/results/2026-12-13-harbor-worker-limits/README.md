# Harbor automatic shutdown and wake with the economy worker limits

[Raw report](sessions.json) from one Linux x86-64 run on Atlas. The
router stopped the worker after 5.095 s with a five-second idle setting.
The PID and cgroup disappeared. Eight simultaneous TLS status calls all
succeeded (130.1–176.2 ms) with one observed new worker, a fresh invocation
ID and zero busy replies. Sampling cannot exclude a short-lived process
between observations.

The temporary systemd unit ran with the economy template's CPU quota
(100 ms per 100 ms), 60 MiB memory.high, 64 MiB memory.max, no swap,
48 tasks, 512 open files and MALLOC_ARENA_MAX=2. The harness checked the
cgroup and process limits on both sides of shutdown. Worker memory peaked
at 11.48 MiB before idle and 4.02 MiB after wake. No OOM events. CPU
throttling counters reached 43.28 and 45.10 million microseconds in the
two worker lifetimes. These cumulative counters are not request latencies.

| Phase | Calls | Ops/s | p50 ms | p99 ms | Max ms |
|---|---:|---:|---:|---:|---:|
| Growth | 20,003 | 571 | 9.76 | 58.26 | 83.82 |
| Updates and deletes | 20,003 | 576 | 9.59 | 58.62 | 92.46 |
| Verification after wake | 20,003 | 635 | 7.80 | 53.35 | 89.99 |

All 40,006 bulk writes and 104 mixed writes were acknowledged. No
unknown outcomes, unexpected refusals, mismatches or verification errors.
Grant-zero reclaim folded two runs, reducing 4,104,876 bytes to 2,006,410.
The mixed checks used 16 keys in each of KV, documents and SQL, including
same-name isolation, six expected refusals and nine scoped checks both
before reclaim and after wake. The temporary unit, loop mount, image,
test keys and processes were removed after verification.

## Reproduce

Use the harness in this directory's commit. Build the server from
`22c1dcbd` with `cargo build --release --locked --features server,packed-sql --bin emda-server --lib -j2`.
The router, SDK and TLS workload helper are also from that revision.
The build used `rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94`.
Python 3.15.3 with OpenSSL 3.5.10 ran the router and SDK.

On a disposable Linux host with systemd, cgroup v2, loop mounts and
nobody/nogroup, run as root. This loads and removes a temporary systemd
unit with two manager reloads. Keep the scratch parent traversable by
the worker. Verify the unit is gone and the image is detached before
deleting the scratch directory.

```sh
umask 077
lab=$(mktemp -d /var/tmp/emda-harbor.XXXXXXXX)
python3.15 -B scripts/benchmarks/economy_harbor_acceptance.py \
  --binary "$PWD/target/release/emda-server" --sdk "$PWD/sdk/python" \
  --deploy "$PWD/deploy/harbor" --root "$lab" --auto-idle-seconds 5 \
  --keys 20003 --clients 8 --sessions >sessions.json
```

SHA-256 digests of the tested files

```text
f640b549a07978f3df43990c90d9ef92d5fd7c00eacc91de07f6acb47b70a6eb  emda-server
de7abd0d81d38cf3137c80cbbbccbfe58c173fcddd2fb4efe6f2ccf56f039f87  scripts/benchmarks/economy_harbor_acceptance.py
3891ffded9ebb0135d04c0b5197d137cc87656b8d2a2e5cd253277983b864fbd  deploy/harbor/route.py
f2b23959428acfabec99f60b37813596f2f0c53d24273501cd64cd314d49a633  sessions.json
```

## Scope

One project on a shared host with a small working set. Clients reused
sessions for bulk phases. Ingress opened a new worker connection per
request. Ingress, router and clients are outside worker accounting.
The temporary unit runs as nobody with its own ext4 image. This did not
exercise the production DynamicUser sandbox, host loss, a saturated
volume or long-term multi-tenant throughput.
