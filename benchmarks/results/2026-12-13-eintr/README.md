# Linux interrupted filesystem calls

[Run 49116640019](https://github.com/Eta06/EMDA-DB/actions/runs/49116640019)
ran the full EINTR job on `7b3232ca1f765fa368d3d66502ddfb6328c5195f`
with clean sources. All nine reports passed the one-shot verifier in CI
and again after download. The [summary](verification.json) records the
SHA-256 of each uncompressed JSON file and the verifier counts.

Of 5,206 injections, 2,900 operations succeeded and 2,306 returned
errors. Both outcomes are allowed where the recovery and publication
checks hold. Each report includes 26 controls. The campaigns include
V2 and V3 and alternate which writable recovery path reopens first.

These probes inject a single returned EINTR at selected syscall ordinals.
They exercise the running Linux kernel and development probe binaries.
They cannot qualify persistent faults, concurrent faults, process loss,
power loss or the release candidate. The standard EIO suite is a
separate job and did not run in this dispatch.

From the repository root, replay the archived checks with Python 3.15.

```sh
set -eu
scratch=$(mktemp -d)
for f in benchmarks/results/2026-12-13-eintr/*.json.gz; do
  gzip -dc "$f" > "$scratch/report.json"
  python3.15 scripts/verify_one_shot_fs_results.py "$scratch/report.json"
done
rm "$scratch/report.json"
rmdir "$scratch"
```
