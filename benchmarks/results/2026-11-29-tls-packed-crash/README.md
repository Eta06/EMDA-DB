# Packed SQL service interruption at artifact replacement

The locked release binary at `00eeb2e1` ran in a Linux aarch64 VM
on ext4. Each fixture created a V3 canonical log, seeded 4,096
rows, prepared an authenticated packed file, and acknowledged
updates to 1,025 distinct rows through the hybrid TLS service.

A small test-only shared library stops the process immediately
before or after renaming the staged file to that fixture's exact
`packed.scan` path. The latter stop happens before control returns
to the caller that synchronizes the directory. The runner waits
for the stopped state, records the visible file, and sends SIGKILL.
It restarts the server without instrumentation and checks every
row through the scoped TLS reader. It shuts the server down,
runs the public staged-file cleanup probe, and repeats exact
row and file checks on a second restart.

| Interruption point | Cases passed | Visible file at stop | Response after restart |
| --- | ---: | --- | --- |
| Immediately before rename | 4 of 4 | Original authenticated file | New projection rebuilt from canonical writes |
| Immediately after rename | 4 of 4 | Replacement authenticated file | Replacement preserved byte for byte |

The 16 restarts checked 65,536 row values. All 8,200 acknowledged
updates survived. Cleanup removed eight abandoned ownership
markers and four staging payloads. The resulting packed file
remained available. These are process interruptions with the host
and filesystem still running. Physical power loss and post-power
mount recovery remain open.

## Reproduction

Use a Linux ext4 fixture directory and extract the
[raw archive](raw-results.tar.gz). Build the source revision
and compile the stop hook. The hook targets only the disposable
fixture subprocess selected by the runner.

```sh
cargo build --release --locked --features server,packed-sql --bin emda-server --example staging_cleanup_failure_probe
cc -std=c11 -Wall -Wextra -Werror -shared -fPIC /path/to/stop_rename.c -o /path/to/stop_rename.so -ldl
PYTHONPATH=sdk/python:. python3 /path/to/crash.py \
  target/release/emda-server target/release/examples/staging_cleanup_failure_probe \
  /path/to/stop_rename.so /path/to/empty-ext4-fixture-directory
```
