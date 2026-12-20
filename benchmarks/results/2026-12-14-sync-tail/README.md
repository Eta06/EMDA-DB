# Mixed workload stalls on Atlas

All 24 economy reclaims coincided with slow calls on all six economy
lanes. Of 148 successful economy calls lasting at least 50 ms, 144
overlapped a reclaim request by at least 10 ms. The longest was a
247.246 ms SQL delete with 239.483 ms of overlap. Ordinary had a single
51.702 ms KV update above the same threshold. Neither profile returned
busy. No worker call reached 250 ms in this short diagnostic.

The [earlier 1.84 s updates](../2026-12-14-wide-soak/) did not recur.
There is no basis here to attribute those outliers to maintenance.
The separate control file's 2,889 fsyncs took at most 11.179 ms. A
10 ms heartbeat saw no intervals of 20 ms or more. Both probes can
miss stalls, including delays local to a container or a different
inode. The probe itself adds writes and CPU load.

## Scope

Atlas Linux x86-64, December 14, 2026 UTC. Ordinary completed 612,986
worker requests at a 512 MiB limit. Economy completed 262,563 at 64 MiB
with both admission and reclaim waits set to 250 ms. Both ran at once
for 24 ten-second cycles plus maintenance with two CPUs per server.
Each cycle included a 64-key atomic write and two checks. Both profiles
passed final state checks before and after clean restart. Neither
server reported an OOM. This diagnostic does not replace the hourly gate.

[Instrumentation](instrument.py) records every worker call of at least
50 ms in a separate file and aborts on trace overflow. The traces and
[host probe](watch.py) use Linux monotonic time with zero namespace
offset. The probe appends 110 bytes to a separate file, replaces a
36-byte user xattr, calls fsync, then waits 100 ms. The heartbeat
runs in a second thread. The overlap metric uses client intervals
including transport. It cannot identify a specific internal lock.

## Reproduction

Use a disposable disk-backed export of `6c9ddf70` with the pinned
Docker images cached. Copy run.sh, instrument.py and watch.py from
here to its root along with the [unsigned archive](../2026-12-14-dependencies/)
named candidate.tar.gz. Run `sh run.sh >run.log 2>&1` once. The script
checks the archive and executable digests and modifies the exported
soak.py in place. See [run.log](run.log) for both driver hashes.

To check the archived reports from this directory run

```sh
shasum -a 256 -c SHA256SUMS
python3 -B review.py
```
