# Service startup, idle cgroups and first data access

Atlas Linux x86-64, same [engine, client drivers and limits as the mixed
KV run](../2026-12-13-equal-budget-kv/README.md), source 5bde56bc, binary
SHA-256 `323a69eee5e6e37a63997d486d7086bcfac4bbc0c6667e7720350cbae7fb1708`.

[Startup and idle medians](startup.md) use three new server containers
per service and a five-second idle interval. Each timer starts before
Docker start. TCP time includes starting and removing a client container
which polls at 100 ms intervals. Query time is cumulative and includes
a second client container, imports, connection and query. EMDA uses
authenticated TLS project status, PostgreSQL uses SELECT 1 and the other
services use ping. SQLite runs inside its caller, with no separate daemon.
These are deployment probes. Do not quote them as engine startup times.

EMDA reopens the small disposable data directory from the preceding
workload. The other servers get fresh container storage. With no idle
timeout EMDA opens storage at boot. This run measures an open, unused
project. Memory is the server cgroup current charge including file cache
at the end of the interval. CPU is the cgroup counter difference. No
long-term density, bill or steady-state working-set estimate follows.

## Separate wake control

A preliminary assertion requiring closed storage failed on ordinary with
the default configuration. For the separate wake run we explicitly set
a 30-second idle timeout. Each process started with closed storage. The
probe checked that state, established a TLS session, timed two missing-key
GETs on the same session, checked both results and confirmed open storage.

| Profile | First GET median µs | Repeat median µs |
| --- | ---: | ---: |
| [Ordinary](wake/ordinary.json) | 1994 | 170 |
| [Economy](wake/economy.json) | 2137 | 166 |

Three samples per profile, warm host cache possible. This excludes TLS
setup and worker creation. For actual process exit and reactivation see
[Harbor](../2026-12-13-harbor-idle-grants/).

## Replay

Use the disposable 5bde56bc export and drivers from the linked comparison.
Put the verified binary at measured-server and create scratch in the export.
From its root, set RESULTS to this directory's absolute path. The patches
preserve the exact experimental drivers independently of later lab edits.

```sh
set -eu
lab=scripts/benchmarks/kv_competitors
patch -o "$lab/idle79.py" "$lab/docker_lab.py" < "$RESULTS/idle.patch"
patch -o "$lab/wake.py" "$lab/idle79.py" < "$RESULTS/wake.patch"
bash "$RESULTS/idle.sh"
python3 -B "$RESULTS/startup_summary.py" idle
bash "$RESULTS/wake.sh"
```
