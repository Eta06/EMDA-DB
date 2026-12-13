# macOS write latency follow-up

One diagnostic run on the same Mac with cd681e61 and the attached
instrumentation. All 116,000 expected values and 4,000 deletions
matched after reopening. Seven of 40,000 writes took at least 10 ms.

- The longest operation (zero-based index 24,448) took 227,342 µs.
  The witness full sync on that thread took 226,726 µs, or 99.7% of
  the elapsed time. This measures wall time, including any descheduling.
- Writes 16,384 and 32,768 took 50 and 53 ms. Both started with 16,384
  overlay entries. Neither emitted an individual log barrier or witness
  full sync event of 10 ms or longer. Profile delta publication at these
  boundaries separately from the synchronous flush.
- The one-second stalls in the original trials did not recur. This run
  cannot establish their cause. Logging can itself affect latency.

The trace records operation index, microseconds, thread and prior overlay
count. Nested sync events record microseconds and thread before the
enclosing operation finishes. The trace excludes shorter events.
Probe SHA-256 was
`9b5e89d782f519d36d1a4cc0c133545f81f4f864ea68e8b0f3f990f63e3a9e5b`.

Reproduce from a disposable clean export of cd681e61 on macOS arm64
with the patch copied into its root and a fresh Cargo target directory.

```sh
set -e
git apply --unidiff-zero sync.patch
CARGO_INCREMENTAL=0 cargo build --offline --locked --release --example economy_index_bench -j4
mkdir sample
for phase in prepare reclaim maint verify-maint
do
  "${CARGO_TARGET_DIR:-target}/release/examples/economy_index_bench" economy-point sample 100000 "$phase" >> out.log 2>> trace.log
done
```
