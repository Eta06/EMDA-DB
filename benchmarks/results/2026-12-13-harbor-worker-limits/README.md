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

## Batched reads on the restarted worker

[Raw ABBA run](batch16.json) using the server, router and SDK at
`9edb4080` and the harness accompanying this report. Use the same
build and command above with `--compare-reads 16`. The worker ran with
the same one-CPU quota, 64 MiB cap and no swap. The host Python came
from `python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d`
with the host OpenSSL 3.5.10.

After the initial full verification, eight clients each opened a fresh
session per pass and read the same contiguous partitions, including
deleted keys. Each pass checked all 20,003 results against the write
model. Partial last batches are included. Latencies cover entire
requests including result checks. Worker CPU uses the change in cgroup
`cpu.stat` usage over the pass divided by the number of keys.

| Keys/request, max | Requests | Keys/s | Worker CPU µs/key | p50 ms | p99 ms |
|---:|---:|---:|---:|---:|---:|
| 1 | 20,003 | 598 | 1,659 | 8.97 | 54.05 |
| 16 | 1,256 | 8,991 | 103 | 8.47 | 55.30 |
| 16 | 1,256 | 9,934 | 101 | 7.97 | 52.07 |
| 1 | 20,003 | 608 | 1,624 | 8.61 | 54.73 |

Averaging the two passes per arm gives 603 versus 9,463 keys/s (15.7×)
and 1,642 versus 102 µs of worker CPU per key (93.8% less). The worker
hit its CPU quota in both arms. This is a small working set on a shared
Linux host. The comparison covers known-key reads after wake and excludes
ingress and router CPU. It does not establish a single-key latency gain,
cold-storage behavior, or a reduction in total deployment cost.

All 40,006 bulk and 104 mixed writes were acknowledged. No unknowns,
refusals of intended writes, verification errors or OOM events occurred.
The worker and cgroup disappeared on idle. Eight of eight concurrent
wake requests succeeded in 155–159 ms with one new observed worker.
Worker memory peaked at 10.91 MiB before idle and 4.17 MiB across
wake and all read passes. These are lifetime peaks shared by the phases.
The test unit, image, temporary build and scratch directories were removed.

```text
8fb3ccbc5ad63bfebebdbc5a4f9e8fb9db2a1e78a41e556562c0a0f1e8c9dadc  emda-server
3bdba0afe56c5e0f7301b291b0b869601adf0dc91ceb6d4390970e98043e5e15  scripts/benchmarks/economy_harbor_acceptance.py
691675bc763c04208f40c90a22c820b01192771d438ec4fbd7986468eb7a2a55  batch16.json
```
