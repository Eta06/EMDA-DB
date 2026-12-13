# Where the first TLS connection spends its time

**Keep initialization on demand.** On this Atlas x86-64 Linux host,
the first 32-byte fill through the server's rustls provider took about
49 ms. The next fill in that thread took about 2 µs. Moving the first
fill before READY cut the first ML-DSA-65 session setup median from
51.5 to 3.7 ms, but launch through the first authenticated GET took
59.3 ms versus 57.9 ms in the control. P-256 showed the same shift.
An eager fill would also charge processes that never serve a request.

The [matched results](summary.md) localize the delay seen in the
[installed worker trial](../2026-12-13-installed-wake/). For bursty
traffic, measure the cost of keeping the worker alive between bursts
with storage closed. This preserves the initialized process and costs
resident memory. A full stop frees the process and pays initialization
again on the next wake. No entropy settings, production code, release
features or router defaults changed.

## Attribution

- The server uses rustls 0.23.46 with AWS-LC. Its SecureRandom implementation
  calls SystemRandom, which invokes RAND_bytes. The [probe](instrument.py)
  times two extra 32-byte calls without recording their contents. Subsequent
  TLS connections use the usual provider, group and cipher suite.
- The [standalone timer](provider.c) links the same static AWS-LC archive
  produced during the probe server build. GNU link-time wrappers forward
  both calls unmodified. In [16 fresh processes](library.csv), one jitter
  entropy collector allocation and one entropy read together accounted for
  a median 99.72% of the first RAND_bytes interval. The symbol prefix and
  function signatures correspond to aws-lc-sys 0.47.0. Recheck both before
  reusing this diagnostic with another release. This attribution comes
  from the library experiment. The server binary has no C timing wrappers.
- The two experiments measure elapsed time. The separate [CPU control](../2026-12-13-installed-wake/cold.json)
  counted 40–60 ms of worker CPU in the first setup at 10 ms resolution.
  Different CPUs, VM entropy facilities and provider versions can differ.

## Session comparison

[Raw nanoseconds](sessions.jsonl) cover 64 worker launches on loopback,
eight per arm and identity. Each process handled two full SDK sessions,
each checking the negotiated TLS settings, expected signature, absence
of session reuse and a missing key. A failed operation or unclean stop
aborts the run. The project was an empty ordinary store, initialized by
one excluded launch per chain. Four fresh private chains ran in P-256,
ML-DSA-65, ML-DSA-65, P-256 order. Each chain ran four rotations of the
four arms, balancing position and predecessor within each rotation set.

- Package uses the [unsigned c07758c6 executable](../2026-12-13-installed-upgrade/).
- Control uses the instrumented executable with no extra provider calls.
- Handler runs the two calls in the first connection handler before TLS.
- Ready runs them in the main thread immediately before readiness.

Time to READY begins before spawn. Session setup begins after the SDK
client is created. Each total runs from before spawn to that GET's return.
Only the first total is in the table. Medians are independent. The TLS
container and library container each had two CPUs of quota and 256 MiB
with swap disabled. The two drivers ran sequentially. This small trial
does not estimate tail latency or production systemd activation time.

## Reproduction

On a disposable Linux host with Docker and the pinned images available,
export `Cargo.toml Cargo.lock src examples tests/fixtures scripts sdk/python
deploy/harbor` from `58d4dcd0` into a private empty directory. Copy
`instrument.py`, `provider.c`, `session.py`, `build.sh` and `run.sh` here
into that directory, along with the retained executable as `emda-server`.
Run `sh build.sh` there with Cargo dependency access, then `sh run.sh`.
The build edits the disposable export only. The package digest is checked
before timing. See [build and package hashes](binaries).

Recheck this archive offline from its directory with Python 3.10+:

```sh
sha256sum -c SHA256SUMS
python3 -B review.py | diff -u summary.md -
```
