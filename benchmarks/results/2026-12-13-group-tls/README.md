# Economy group encoding over mixed TLS under 64 MiB

**Restore the base implementation.** The direct buffer removed an
allocation but did not show the expected memory benefit on the server.
At 64 KiB, buffer process peak RSS was higher in all eight pairs
(median paired +1.8%). Cgroup peak changed by +0.4%. Write p99 did
improve by 20.1% with seven wins, a promising large-value result.
At 64 bytes, throughput fell 8.4%, server CPU per operation rose 8.2%,
write p99 rose 14.2% and GET p99 rose 16.6%. Both p99 changes exceed
the 10% regression limit. Small-write p99 was worse in five pairs.
Shared-host noise and only eight pairs limit causal conclusions.
A general change needs stronger evidence across both sizes.

All 89,600 timed requests passed, comprising 53,760 acknowledged writes
and 35,840 checked GETs. Restart verified 22,016 live values and 17,920
absences. There were no OOM events. Maximum measured load cgroup peak
was 48,037,888 bytes. The [earlier embedded measurements](../2026-12-13-group-split/)
remain valid for their separate workload. This server comparison
supersedes the earlier decision to ship that change.

## Design and limits

Compare bc1f0c13 (base) with 05087e15 (buffer) using the same Python
SDK and two uninstrumented release builds with server and packed-sql.
The only product diff is the [direct group encoding change](../2026-12-13-group-split/).
This measures source builds on one shared host. Neither binary is a
signed release candidate.

Each trial starts from a new private project and certificate, with three
server lifetimes for seeding, timing and restart verification. The server
uses a disk-backed ext4 directory on Atlas x86-64, Linux 6.12.118, two
CPU equivalents, MALLOC_ARENA_MAX=2, a 64 MiB cgroup limit, no swap and
a 256 MiB economy data quota. Python runs in a different container with
two CPU equivalents in the server's isolated network namespace. The SDK
requires TLS 1.3 with X25519MLKEM768 and TLS_AES_256_GCM_SHA384.
Certificates are self-signed RSA test identities.

The [existing mixed driver](../2026-12-13-tls-gather/mixed/gather_mixed.py)
provides the workload, client and project setup. No wait-window probe
is enabled. Four processes warm a persistent TLS session each, then
issue disjoint closed-loop streams of 40% GET, 20% insert, 20% overwrite
and 20% delete. Each lane uses a pool of 32 overwrite keys. Every GET is
checked. After clean server shutdown, the client verifies every expected
value and absence and compares the complete key listing. Only the final
state of a repeatedly modified key is checked on restart. No power loss,
SIGKILL, competing tenants, reclaim under quota pressure or idle wake
is tested here.

Eight pairs per size use a different workload seed for each pair.
Order alternates within each pair of trials and size order changes every
two pairs. Small and large trials have 4,000 and 1,600 operations each.
Four 160-operation smoke trials are checked separately. The
[table](table.md) reports medians of trial metrics. Changes are medians
of within-pair percentage changes, which can differ from ratios of
medians. Wins count strictly better paired observations. Latencies use
nearest rank, pooling a trial's clients, and include SDK work. CPU uses
the load server's cgroup counters around the timed operations. RSS is
the server process VmHWM before shutdown. Cgroup peak includes file
cache. Neither is a measurement of temporary allocation counts.
Commit counts use group syncs plus single commits during the load.
Only resource metrics for the load process enter the comparison.

## Reproduction

From a checkout containing this directory and both commits, export to
a fresh Linux lab with Docker, GNU tar, Python 3.13 and OpenSSL. Cache
the Rust image pinned in build.sh and the Python and Debian images
pinned in gather_mixed.py. The driver uses only disposable containers
and storage. Preserve results before removing the lab.

```sh
set -eu
lab=$(mktemp -d /var/tmp/emda-group-tls.XXXXXXXX)
out=benchmarks/results/2026-12-13-group-tls
git archive --prefix=base/ bc1f0c13 Cargo.toml Cargo.lock src examples tests/fixtures sdk/python | tar xf - -C "$lab"
git archive --prefix=buffer/ 05087e15 Cargo.toml Cargo.lock src examples tests/fixtures sdk/python | tar xf - -C "$lab"
cp "$out"/build.sh "$out"/run.py "$out"/review.py "$lab/"
cp benchmarks/results/2026-12-13-tls-gather/mixed/gather_mixed.py "$lab/"
cd "$lab"
sh build.sh
sha256sum -c servers.sha256
python3 -B run.py --smoke >smoke.jsonl
python3 -B run.py >runs.jsonl
python3 -B review.py
```

For offline review, run `python3 -B review.py` from this result directory.
After the run started, the archived scripts gained checkout-relative
import support, argument checking and additional offline checks for
throughput, OOM and smoke results. Workload and timing code are unchanged.
