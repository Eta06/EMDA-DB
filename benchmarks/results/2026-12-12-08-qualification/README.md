# 0.8.0 candidate qualification

Source `09d5af8ed21d9321fe5eb7a0a1f674ba11cda18b`, clean Git export.
These reports describe the Linux x86-64 lab build. The release workflow
builds a separate binary on Ubuntu and must check it independently.

## Linux build and package

On Atlas, build in the repository root with two CPUs using
`rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94`.

```sh
cargo build --locked --release --features server,packed-sql --bin emda-server -j2
```

Binary SHA-256 `beaad52d924edf2690ca403eec1dc9cf0c98bcc3cd484841990e11deb14961ee`.
The package builder and verifier ran on macOS with Cargo metadata
filtered for x86_64-unknown-linux-gnu. The lab archive had SHA-256
`285db9470feb139171f34e0ffe783df6699986efb1b33674299ad8235de9b4b2`.
After transfer and unpacking on Linux, both checksum lists passed and
`cmp` confirmed the executable matched the original.

Tests ran without external networking in
`python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d`.
Mount the unpacked executable as /server and preserve the repository
layout under /repo. The first attempt at /sdk failed before starting
the server because the tests derive the checkout root from parent paths.

```sh
cd /repo/sdk/python
EMDA_SERVER=/server python -B -m unittest test_conditional_kv test_sql_oracle \
  test_emda_db.ClientTest.test_ordinary_and_economy_documents_idle_wake_reclaim_and_restart
cd /repo
python -B scripts/harbor_transfer_drill.py /server --tenants 8
```

All ten TLS tests passed in a container limited to 256 MiB.
The [eight-tenant transfer drill](transfer.json) passed in a separate
128 MiB container with two CPUs. Peak memory was 49,553,408 bytes.
The drill deliberately interrupts routing and checks subsequent recovery.

## Previous writer

The [process-loss upgrade](upgrade-linux.json) used the published 0.7.0
archive after both checksum checks. Follow the
[drill](../../../docs/UPGRADE_DRILL.md#process-loss-during-the-070-upgrade).
Ordinary and economy recovered all acknowledged changes. Both retained
the old value for the one unconfirmed write. The point reached on the
server before each kill was unobserved. This does not test power loss.

## Sustained mixed service checks

Use a private ext4 directory for TMPDIR. Start both workers together
with two CPUs each and swap disabled. The clients run in their own
containers. Only economy limits glibc to two arenas. Both workers
share the disk and other activity on the machine. The Linux build above
ran directly from target/release. It matches the extracted executable.

```sh
script=scripts/benchmarks/kv_competitors/soak.py
python3 "$script" target/release/emda-server ordinary --memory-mib 512 --cycles 60 --interval 15 >ordinary.json &
a=$!
python3 "$script" target/release/emda-server economy --cycles 60 --interval 15 >economy.json &
b=$!
wait "$a"
wait "$b"
```

The [workload](../2026-12-12-mixed-soak) uses two independent clients
per model and 8,192 locations each for KV, documents and SQL. The counts
below exclude preload and final verification. The last column reports
the highest successful p99 across the individual operations and clients
of each model. Explicit busy responses do not update the model.

| Profile and model | Verified reads | Acknowledged writes | Busy | Highest p99 ms |
|---|---:|---:|---:|---:|
| [ordinary](ordinary.json) kv | 321,238 | 482,531 | 0 | 8.227 |
| [ordinary](ordinary.json) document | 223,888 | 335,339 | 0 | 8.431 |
| [ordinary](ordinary.json) sql | 383,394 | 575,588 | 0 | 6.047 |
| [economy](economy.json) kv | 103,321 | 155,772 | 1,939 | 17.559 |
| [economy](economy.json) document | 195,726 | 293,091 | 1,947 | 14.648 |
| [economy](economy.json) sql | 97,177 | 145,651 | 1,964 | 24.741 |

| Profile | Limit MiB | Mixed time s | Load peak MiB | Sampled anonymous peak MiB | Restart peak MiB | Verified absent |
|---|---:|---:|---:|---:|---:|---:|
| Ordinary | 512 | 901.28 | 125.27 | 18.15 | 7.16 | 3,448 |
| Economy | 64 | 911.09 | 12.64 | 6.10 | 7.43 | 3,452 |

Each successful run checked 24,576 locations both before and after
restart against the same model digest. Neither cgroup recorded an OOM.
Peaks include file cache. Anonymous memory samples taken ten seconds
apart can miss brief spikes. The two fresh processes could reuse page
cache. Only economy performed 60 grant-zero reclaims, the slowest
taking 309.11 ms. This trial does not isolate the performance effect
of the different memory budgets or maintenance schedules.

The long-running SSH client did not exit after both drivers finished.
Both remote reports were published by conditional rename on driver
success, both error logs were empty, and the drivers and their
containers had exited. The downloaded reports matched their remote
SHA-256 digests before the idle client was stopped.

## Surviving external client

The [two-host process-loss drill](../../../docs/DURABILITY_OBSERVER.md#two-host-process-loss-drill)
used this lab binary on Linux and a separate macOS arm64 client with
Python 3.15, an SSH tunnel and the 0.8 SDK. For each run the client
journaled 1 KiB conditional writes to a fresh project. A Linux supervisor
requested SIGKILL after the client observed the target count. The worker
ran directly on the host without a separate cgroup cap.

[Six reports](observer.jsonl) account for 285 acknowledged mutations.
All six restarts matched point reads of the 256 planned keys and the
complete live listing. In three runs the last unconfirmed operation had
taken effect. In the other three the previous state remained. The client
made no second attempt. These are process interruptions with a surviving
filesystem and no simulated media failure.
