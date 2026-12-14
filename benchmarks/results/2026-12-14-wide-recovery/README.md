# Maximum-width KV commits after SIGKILL

All 80 Linux restarts passed on the [same server binary](../2026-12-14-atomic-width/)
used for the throughput comparison. The [log](linux.log) records the
binary and test SHA-256 digests and every result. Each of ten trials
used eight fresh projects with one process loss per project.

| Point of interruption | Allowed recovered group | Ordinary | Economy |
|---|---|---:|---:|
| Last byte of application frame withheld | Before | 10 before | 10 before |
| Entire frame sent, no reply read | Before or after | 10 before | 10 before |
| Independent reader saw all changes, writer reply unread | After | 10 after | 10 after |
| Writer received acknowledgement | After | 10 after | 10 after |

Each session wrote 64 distinct 1 KiB values and waited for an ACK.
The second group replaced 32 and inserted 32 more, leaving 32 controls.
After SIGKILL a new process had to serve the expected grouped and
individual reads, list exactly the live keys, then accept and return a
fresh 64-key write. The offline test changed each of the 96 positions
in turn to check that the verifier rejects partial recovery.

The full-send cut does not show how far the server got. The independent
reader forced a separate cut after publication. Neither cut targets a
particular filesystem operation. The observer and server ran in one
container with loopback TLS and a surviving kernel on Atlas x86-64.
This leaves physical power failure and signed-candidate testing open.

## Repeat

On Linux with the pinned Docker images available, export revision
`1a484b43` into an empty directory. Copy the
[test](../../../scripts/tests/test_wide_kv_recovery.py) to scripts/tests/
and [run.sh](run.sh) to the root of that export. From the root run

```sh
set -e
sh benchmarks/results/2026-12-14-atomic-comparison/build.sh
sh run.sh >linux.log 2>&1
```

Require ten OK lines, no skips and all eight outcomes in every trial.
The [package gate](../../../scripts/check_packaged_recovery.py) runs
the live test once per upgrade baseline and rejects skips.
