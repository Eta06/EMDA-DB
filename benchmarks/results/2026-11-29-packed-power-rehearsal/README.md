# Packed SQL recovery rehearsal on Raspberry Pi 5

The exact `v0.3.1` server (`e90e75dc`) ran on a Raspberry Pi 5 using an ext4 NVMe fixture. The controller on a separate Mac synchronized one receipt per run before verifying recovery. Each run used a fresh database, a loopback TLS 1.3 listener, and a dataset-scoped reader. This fixture used classical TLS key exchange. The earlier [Linux interruption drill](../2026-11-29-tls-packed-crash/README.md) tested hybrid TLS.

| Process stopped at | First recoverable packed file | Acknowledged updates retained | Row values verified across two opens | Staged cleanup |
| --- | --- | ---: | ---: | --- |
| Before replacement rename | Original | 1,025 | 8,192 | 1 marker and 1 payload |
| After replacement rename, before directory sync | Replacement | 1,025 | 8,192 | 1 marker |

The verifier checked the projection HMAC and its canonical log prefix independently. It also rejected a receipt marked as physical when the board still had the same boot ID. Both runs killed only the fixture server. NVMe power-loss qualification remains open.

## Reproduce the rehearsal

Use the `v0.3.1` source checkout and build the release server and cleanup example on Linux with `cargo build --locked --release --bin emda-server --example staging_cleanup_failure_probe`. Put the probe sources in a disposable directory and compile the hook with `cc -shared -fPIC -O2 -o stop_rename.so stop_rename.c -ldl`. Run from the tagged checkout with `PYTHONPATH=sdk/python:.` and Python 3.11 or newer. Use absolute paths to the binaries, scripts, hook, and a fresh fixture directory. Run the observer from a separate host with a new receipt path for each phase.

```text
python3 power_observer.py RECEIPT ssh TEST_HOST 'cd CHECKOUT && PYTHONPATH=sdk/python:. python3 PROBE arm SERVER FRESH_FIXTURE SHIM before --simulate'
ssh TEST_HOST 'cd CHECKOUT && PYTHONPATH=sdk/python:. python3 PROBE verify SERVER FRESH_FIXTURE CLEANUP' <RECEIPT
```

Repeat with `after`, a new fixture, and a new receipt. [Recorded results](results.json) omit fixture paths, process IDs, and boot IDs. Physical verification requires a dedicated test device, a controller receipt, a changed boot ID, and both recovery checks.
