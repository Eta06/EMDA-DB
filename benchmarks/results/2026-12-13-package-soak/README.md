# One-hour mixed load on the Linux development package

Atlas x86-64, 2026-12-13 16:12:50–17:13:58 UTC. Both profiles ran at once on
the same host with the [unsigned b8d2927c build](../2026-12-13-linux-route-cost/BUILD-INFO.json)
also used for [KV comparisons](../2026-12-13-package-kv/) and
[upgrade tests](../2026-12-13-package-skew/). The server reports 0.9.0.
Use the binary digest in [verified.json](verified.json) to identify it.

| Observed | Ordinary | Economy |
|---|---:|---:|
| Load seconds | 3,607.30 | 3,623.72 |
| Successful reads | 4,083,355 | 1,713,833 |
| Acknowledged writes | 6,126,353 | 2,574,884 |
| Busy replies (KV / document / SQL) | 0 / 0 / 0 | 2 / 3 / 1 |
| Worst successful operation bucket p99 in ms (KV / document / SQL) | 7.291 / 7.415 / 5.231 | 16.440 / 11.944 / 20.943 |
| Load cgroup peak / limit in MiB | 476.57 / 512 | 12.95 / 64 |
| Restart cgroup peak in MiB | 6.71 | 9.53 |
| Server CPU µs per completion | 208.33 | 201.27 |
| Device bytes written per acknowledged write | 3,325.96 | 4,304.53 |

After load and again after restart, all 24,576 positions per profile
(including expected absences) matched each profile's model. Neither cgroup
reported OOM. Economy completed 120 grant-zero reclaims with a median of
169.3 ms and maximum of 300.99 ms. Its six busy replies are separate from
completed operations. Workers paused 10 ms on busy and continued the mix.

Each server had two CPUs of quota and no additional swap. Each workload
used two workers per API, 8,192 keys per API and 120 cycles of 30 seconds
plus maintenance time. Economy used two malloc arenas and **nondefault
250 ms waits** for reclaim and admission. The reported p99 is the maximum
across individual worker/action buckets for that API, excluding refusals.
Cgroup peak includes file cache. Device counters include maintenance.
This shared-host run cannot isolate a performance change or predict costs
at other working set sizes. Restart checks cannot establish power-loss
durability. The signed candidate still needs its own run.

## Replay

Use a disposable disk-backed Linux directory with Docker and the pinned
images from the [driver](../../../scripts/benchmarks/kv_competitors/soak.py).
Extract scripts and sdk/python from 9175ce34ed7e9cfdad87a1ae2cf687664a6c3544
there. Add [run.sh](run.sh) and the original candidate.tar.gz and run
`sh run.sh` there. It checks both package and binary pins. A rebuild needs
its own pins and evidence directory. The [log](run.log) omits the temporary
directory prefix. To recheck the archived reports offline from this folder
with that driver revision, run the following commands in Bash.

```sh
set -eo pipefail
sha256sum -c SHA256SUMS
python3 ../../../scripts/benchmarks/kv_competitors/verify_soak.py ordinary.json economy.json \
  --binary-sha256 f336bf6593a4bda507bb3be878e157b8609203c5a16f49d50fb1a8d61b1b5c9a | diff - verified.json
```
