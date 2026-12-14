# Small PUT repeat with a duplicate SDK

## Results and incomplete attempt

Across six completed launches the earlier ordinary p99 increases were
smaller but still positive in five of six pairs at both sizes. The table
shows medians of per-launch p99s and the median of within-launch changes.
The last column is the median absolute gap between identical SDKs.

| Profile | Bytes | p99 A/B ms | B minus A ms | Same SDK absolute gap ms |
|---|---:|---:|---:|---:|
| Ordinary | 64 | 4.211/4.263 | +0.097 | 0.081 |
| Ordinary | 1024 | 4.166/4.280 | +0.122 | 0.070 |
| Economy | 64 | 4.362/4.185 | −0.161 | 0.132 |
| Economy | 1024 | 4.307/4.339 | +0.016 | 0.137 |

All 43,200 timed writes and 1,296 warmups in the completed launches
matched after restart. Median p50 stayed within 0.005 ms across A and B.
The ordinary 1 KiB result still warrants a Linux repeat. Individual p99
increases reached 0.989 ms. The samples cannot establish a cause.

**One additional launch was incomplete.** In the initial trial 5 the B
session raised `ResponseUnknownError` reading a reply length in
`_decode_response`. The original output was truncated. Neither the failing
operation nor the underlying cause was established. The temporary store
was cleaned up on exception. No partial timing row was emitted and no
operation was retried. The archived trial 5 is an independent replacement
on a fresh store. The replacement driver adds operation and key diagnostics
on failure and a `--trial` option. For future runs the checked-in driver
also retains the private trial directory on exceptions. It contains
test credentials and keys. Keep it local, save stderr separately and
remove the directory after investigation. These data describe completed runs only.

## Scope

The [previous single interleaved run](../2026-12-14-python-point-put/)
saw ordinary p99 rise from 4.93 to 6.06 ms at 64 bytes and 4.20 to
5.88 ms at 1 KiB. The 64-byte call uses the original encoder with an
additional eligibility check. At 1 KiB the new encoder applies.

Six fresh macOS arm64 trials used Python 3.15.2 and
the same loopback hybrid TLS server as the earlier run. SHA-256
`6176ec0209e54c2f6912781ceeefa65c71fef684bb013d2d871c316ed3d55ff4`.
Session A used the SDK at 85088ae6 and B used 79b0983d. A third
independent session C loaded the same SDK bytes as A on even trials
and B on odd trials, starting at trial zero. All three sessions wrote
serially. Each launch used one of six session creation orders. Profile
and size order reversed on alternate launches, so the identity of the
duplicate is coupled to workload order.

Each profile and size used 18 warmup triples and 600 measured triples.
The driver cycled all six permutations of A, B and C, moving the
starting permutation forward one step per launch. Each session inserted
a distinct key and deterministic payload on each call. The clock covers
kv_put including two client process CPU timer calls. It excludes payload
generation. All sessions reconnected after a clean server restart to
check every byte. The driver emits a trial only after successful readback.

Rows in the compressed file give profile, size, ordinal, session, client
process CPU ns and elapsed ns. The reviewer checks SDK identities across
launches and rejects missing, reordered or extra rows. It uses the 594th
of 600 sorted latencies for p99. A single launch's tail therefore depends
on very few calls. Per-trial deltas compare B with A and C with its
identical SDK in the same launch. The control measures run variation
under these conditions. It gives no formal equivalence bound.

## Replay

Review the archive with `python3.15 -B review.py` here. For fresh results
set SERVER to an absolute trusted server path. From the repository root

```sh
set -eu
root=$PWD
out=$(mktemp -d)
cp benchmarks/results/2026-12-14-python-put-control/*.py "$out/"
for arm in A B; do
  case "$arm" in A) rev=85088ae6 ;; B) rev=79b0983d ;; esac
  mkdir -p "$out/$arm/sdk/python"
  git show "$rev:sdk/python/emda_db.py" > "$out/$arm/sdk/python/emda_db.py"
  ln -s "$SERVER" "$out/$arm/server"
done
cd "$out"
PYTHONPATH="$root/scripts:$root/benchmarks/results/2026-12-12-payload" \
  python3.15 -B control.py > control.jsonl
gzip -n control.jsonl
python3.15 -B review.py
```

## Follow-up diagnostics

The current driver records `failure.json` inside the retained directory
when a measured call, warmup or verification fails. It identifies the
phase, synthetic key, trial, binaries, SDKs, exception and cause types,
OS error number when available, and server exit status at observation.
A null exit status means the process had not exited when polled.
`gap_ns` measures from the previous call's return on the same session
(or its opening) to the failing call's start. `elapsed_ns` measures
the failing call. These are client timestamps. Neither duration can
prove a server timeout or commit.

On macOS a deliberate 1.4 s pause before ordinary/64/-17/A produced
`ResponseUnknownError` caused by EOF with a 1.415 s gap and a live
server. The [integration test](../../../sdk/python/test_kv_session_loss.py)
also shows that a missing reply after a successful write produces the
same client error. It checks the actual state in both profiles on a
fresh connection and again after restart. These reproductions leave
the original failure unexplained.
