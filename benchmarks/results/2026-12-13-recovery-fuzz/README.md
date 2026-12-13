# Timed Linux recovery and query fuzzing

[Run 49116637358](https://github.com/Eta06/EMDA-DB/actions/runs/49116637358)
completed on `7b3232ca1f765fa368d3d66502ddfb6328c5195f`.
All four jobs succeeded. Each of the 50 targets declared in
`fuzz/Cargo.toml` reported 61 seconds, totaling 1,253,300 libFuzzer runs.
Runs can repeat inputs. A bounded campaign cannot prove the absence of defects.

The [workflow](../../../.github/workflows/fuzz.yml) used nightly-2026-11-03
and cargo-fuzz 0.13.2 on Ubuntu 24.04. The [summary](summary.json) includes
the SHA-256 of the full output from `gh run view 49116637358 --log`.
The archived [extract](targets.log) retains only invocations and completion
counts. The replay below gives the same target counts and durations, with
a different log digest for the shorter input. It compares recorded job
outcomes and logs, without authenticating the GitHub run or repeating it.

```sh
dir=benchmarks/results/2026-12-13-recovery-fuzz
python3.15 -B scripts/verify_fuzz_run.py "$dir/jobs.json" "$dir/targets.log" \
  7b3232ca1f765fa368d3d66502ddfb6328c5195f
```

Repeat the workflow after freezing the release candidate, then verify
the new log and job metadata against that exact commit and its manifest.
