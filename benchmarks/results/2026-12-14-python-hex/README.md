# Python atomic write frame CPU

For 16 immutable 4 KiB values, median CPU per frame fell from 81.15
to 70.48 µs on Linux x86-64 and 14.82 to 12.39 µs on macOS arm64.
For bytearray inputs the respective decreases were 13.6% and 14.1%.
The immutable case's traced peak dropped from 275,857 to 273,033 bytes
on both hosts. This measures validation, snapshots and encoding with
prebuilt inputs. It excludes network, TLS, server and disk time.

A is c4ade235. B builds hex bytes directly for exact bytes up to
64 KiB in the existing large-batch path. It also combines adjacent
JSON delimiters and reserves a slot for the length prefix. The
[unbounded Linux pilot](pilot.json) took 166 vs 87 µs for one
130,000-byte value. A [different size sequence](sizes.json) reversed
that result. The cause is uncertain. B retains the original conversion
above 64 KiB. The final 130,000-byte Linux case took 85.79 vs 84.15 µs.
Subclasses retain the original conversion to avoid custom buffer methods.
All-small batches use unchanged code. Timing variation even in that
control cautions against extrapolating to other machines.

## Reproduction

From the checkout introducing this report, run in a fresh directory.

```sh
repo=$PWD
cd "$(mktemp -d)"
git -C "$repo" show c4ade235:sdk/python/emda_db.py >A.py
cp "$repo/sdk/python/emda_db.py" B.py
cp "$repo/benchmarks/results/2026-12-14-python-hex/encode.py" .
python3.15 -B encode.py >mac.json
# On Linux with the same A.py, B.py and encode.py
docker run --rm --network none --pull=never --cpus=1 --memory=512m --memory-swap=512m \
  -v "$PWD:/work:ro" -w /work python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d \
  python -B encode.py >linux.json
```

Run `python3 review.py` beside both reports to compare SDK and frame
hashes and print medians. Five ABBA cycles give ten process CPU samples
per arm, each averaging 1,000 calls. The allocation probe uses tracemalloc
on a separate call. Samples share a process and allocator history.
The macOS Python 3.15.2 SDK suite passed 70 tests with a local debug
server (SHA-256 e65d5c44c437facc04314baa9a59214a509dfa069060d53dc7b65a02722071ac).
The API, wire, frame parity and Node consumer suites passed 15 tests.
