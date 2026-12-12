# Mixed model load, maintenance and restart

Atlas Linux x86-64, TLS sessions, Rust 1.100.0, SDK and workers at
`742e2516`. The two independent server containers shared the host during
the final trial on the same ext4 volume (/dev/vda4). Each had two CPUs,
64 MiB and swap disabled. The SDK
drivers ran in separate containers outside the memory budget. The
economy worker used MALLOC_ARENA_MAX=2. The server binary SHA-256 was
`d2791be549cd433776b61f1dd8826558ae7ee2e4908b13a496126936befdeab5`.
The ordinary worker had 1 GiB log limits for both stores. Economy had
a shared 256 MiB data budget. Neither fixture started with a warm dataset. No host caches were flushed.

Each project started with 8,192 keys, 8,192 JSON documents and 8,192 SQL
rows. Each of six clients owned a disjoint half of one data model. Clients
drew from the first tenth of their half with 80% probability and from
the entire half otherwise. Per request there was a 40% chance of reading.
For a present key the remaining possibilities were 10% delete and 50%
update. An absent key was inserted on any mutation. An explicit busy
response left the model unchanged and was followed by a 10 ms pause.
The next request was a new draw. Other errors ended the trial.

The driver checked every successful read during churn. Only acknowledged
changes advanced the per-key model. It compared all 24,576 locations,
including deletions, before shutdown and after fresh process startup.
The final read pass used the same model with a matching SHA-256. These
checks concern the specified keys and do not detect unexpected extra
keys outside the fixture. Both profiles used 20 intervals of 15 seconds.
Only economy ran a blocking grant-zero reclaim after each interval.
The two runs have different operation counts and maintenance workloads.
This is a stability exercise, not a throughput ranking.

## Final trial on ext4

| Model | Verified timed reads | ACK writes | Busy | Highest lane p99 ms |
|---|---:|---:|---:|---:|
| [ordinary](ordinary.json) kv | 106,496 | 160,414 | 0 | 8.293 |
| [ordinary](ordinary.json) document | 75,096 | 112,362 | 0 | 8.573 |
| [ordinary](ordinary.json) sql | 128,698 | 193,283 | 0 | 6.060 |
| [economy](economy.json) kv | 35,113 | 52,931 | 640 | 17.283 |
| [economy](economy.json) document | 66,560 | 99,454 | 647 | 12.545 |
| [economy](economy.json) sql | 33,069 | 49,670 | 650 | 22.403 |

Highest p99 is the largest per-client, per-operation p99 for successful
requests. Memory samples include file cache up to the pre-stop sample.
No OOM events were observed. Restart may reuse cached pages.

* ordinary load peak 55.53 MiB.
* ordinary restart peak 7.78 MiB.
* ordinary mixed phase 300.39 s. Verified 3,403 absences on each final pass.
* economy load peak 12.56 MiB.
* economy restart peak 9.41 MiB.
* economy mixed phase 303.63 s. Verified 2,923 absences on each final pass.
* 20 reclaims folded one run. Slowest reclaim 241.24 ms.

Run `python3 verify.py` in this directory to recheck the archived
settings, counters, restart digest and the six rows above.

| Worker | Successful operations/s | Server CPU s | Server writes MiB | Server reads MiB |
|---|---:|---:|---:|---:|
| Ordinary | 2,584 | 179.38 | 1,573.66 | 0 |
| Economy | 1,109 | 78.79 | 944.26 | 0 |

Rate counts successful workload operations over the mixed phase including
maintenance pauses. CPU and block I/O cover the server cgroup from startup
through preload, churn and final verification before stop. Both workloads
hit the page cache. Block counters on the virtual disk exclude host-side
effects. The trials overlapped other lab work, including the tmpfs controls.

## Failures during development

- At `eb3c756a` ordinary returned `internal` during a document read.
  Mixing KV and documents put the live index over 16,384 keys. The
  equivalent local regression failed before and passed after the fix.
  [Economy](initial-economy.json) finished independently. This first
  version of the driver used equivalent SQL status strings built by
  appending a suffix instead of a dictionary lookup.
- At `7a72b4a6` the 32-key ordinary smoke exposed `conflict` on a
  document read when an unrelated key changed. That point read checked
  the whole generation. The final worker checks the schema and document
  locations plus log generation. The existing standalone Rust `get`
  retains its original conflict semantics.
- Each failure stopped its own test. Neither partial run is included in
  the successful results. The ordinary server still has transaction
  snapshot ceilings, documented in the [server guide](../../../docs/SELF_HOSTED_SERVER.md).

## RAM-backed controls

Atlas mounts /tmp as tmpfs. In a container without swap, writes to that
mount consume the memory budget until those files are removed. These
diagnostic runs do not measure disk throughput or durable storage.

- The first ordinary run at 64 MiB lost a KV delete response. Docker
  recorded an OOM kill and exit 137 for container `6274a19e9153`.
  A [fresh trial](tmpfs-repeat-oom.json) failed during a KV put. Limiting
  glibc to [two arenas](tmpfs-arena-oom.json) also ended in an OOM kill
  during a put. All three outcomes were unknown. No mutation was retried.
  The two JSON files preserve Docker exit state and ten-second samples.
- The [512 MiB ordinary control](tmpfs-control.json) completed. Its
  pre-stop memory.stat reported 67,309,568 bytes in shmem, already more
  than the entire 64 MiB cap. Total peak was 85.77 MiB.
- [Economy](tmpfs-economy.json) completed with 2,166,784 bytes in shmem
  at the pre-stop sample and a total peak of 16.19 MiB. Periodic reclaim
  removes old files. This observation does not establish a bound.

## Reproduce

Use a disposable Linux Docker host with cgroup v2. Build in
`rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94`.
The server and client images are pinned in
[docker_lab.py](../../../scripts/benchmarks/kv_competitors/docker_lab.py).

```sh
cargo build --release --locked --features server,packed-sql --bin emda-server
export TMPDIR="$(mktemp -d /var/tmp/emda-trial.XXXXXXXX)"
df -T "$TMPDIR"
script=scripts/benchmarks/kv_competitors/soak.py
python3 "$script" target/release/emda-server ordinary >ordinary.json &
a=$!
python3 "$script" target/release/emda-server economy >economy.json &
b=$!
wait "$a"
wait "$b"
rmdir "$TMPDIR"
```


Use the [driver at b7ab60ed](https://github.com/Eta06/EMDA-DB/blob/b7ab60ed/scripts/benchmarks/kv_competitors/soak.py)
with the server at the revision above. The measured ext4 runs set TMPDIR
explicitly before the driver gained a check for RAM-backed directories.
The original 742e2516 driver on tmpfs omitted periodic memory samples.
The first ordinary failure and the two economy controls used that version.
