# Economy idle shutdown after reclaim

On Linux x86_64 with a two-second idle timeout, 2453567b kept an
otherwise idle store open for over 30 seconds. During a reclaim, a reaper
pass could see no scheduled deadline. Returning to open did not wake it.
The regression test reproduced the lost notification on a drain timeout.
It now checks both rollback and successful reclaim with a reaper pass
forced while the lease is draining.

Reproduce from the repository root on a disposable Linux Docker host:

```sh
python3 scripts/benchmarks/economy_documents_acceptance.py remote \
  --ssh HOST --rev 4b37a997 --out /tmp/emda-docs-recheck
```

The [report](report.json) covers a server under a 64 MiB memory limit,
no swap and two CPUs. Four external client workers loaded 12,000 documents
and 12,000 KV keys, then ran two update rounds. The write phase recorded
76,595 acknowledgements, zero refusals and zero unknown outcomes.
Reclaim with no extra grant reduced usage from 31,660,025 to 9,011,604
bytes in 0.39 seconds. Peak cgroup memory was 45.39 MiB with zero OOM events.

The store reached closed after reclaim. On idle wake, graceful restart
and restart after SIGKILL, one of eight simultaneous requests succeeded
and seven received busy. All subsequent model checks passed. The kill
occurred between operations. This exercises process restart, with no
power-loss or in-flight write claim. The harness removed its containers
and temporary directory. This was a local release build on Linux, separate
from the package built by the GitHub release workflow.
