# Single-key PUT encoding in the Python SDK

The standard unsharded Client and Session now hex-encode immutable
values of at least 512 bytes directly to ASCII bytes. This avoids an
intermediate Unicode string and a second scan of the full payload for
characters needing JSON escaping. Keys and credentials still pass through
the JSON encoder. Raw request dictionaries retain the input checks.
Bytearrays, subclasses and sharded writes retain the previous conversion.

## CPU and memory

On macOS arm64 with Python 3.15.2 the median CPU cost of preparing a
64 KiB PUT fell from 37.62 to 5.35 µs. The traced Python allocation
peak for that call fell from 393,882 to 262,859 bytes. At 4 KiB the
corresponding changes were 3.51 to 1.51 µs and 25,242 to 17,099 bytes.
The 64-byte control took 1.23 and 1.25 µs.

[Local screen](mac.json) with the transport replaced by frame capture.
Each size used five ABBA cycles, with the same prebuilt bytes in both
arms. The driver checks exact frame equality before timing and after
each block. Tracing covers one separate call per arm and size, excluding
pre-existing objects. These numbers exclude TLS and storage and do
not measure process RSS.

## Durable TLS writes

Both SDKs used the same local release-mode server, SHA-256
`6176ec0209e54c2f6912781ceeefa65c71fef684bb013d2d871c316ed3d55ff4`.
The [driver](../2026-12-12-put/writes.py) opens fresh stores, writes
over persistent hybrid TLS and checks every value after a clean restart.
Each pair alternates the SDK order relative to the preceding pair.
Both profiles share a server, ordinary first. Sizes always increase.
Other host activity and filesystem cache effects remain uncontrolled.
This comparison isolates the SDK revision. Repeat on Linux and on the
signed candidate before making deployment claims.

The [eight pairs](tls.jsonl) verified 46,080 timed writes and 2,048
warmups. Median driver CPU per 64 KiB PUT dropped in eight ordinary
pairs and seven economy pairs. The 64-byte control varied substantially.
Ordinary throughput was 331 vs 281 PUT/s and economy 327 vs 279.
Economy 64 KiB p99 rose from 5.17 to 6.58 ms.

A [second run](paired.json.gz) kept both sessions open on the same
server. For each pair the clients wrote distinct keys serially, reversing
order every pair. Both sessions verified their own keys after restart.
All 8,192 timed writes and 256 warmups matched. Each cell below includes
512 measured calls per SDK. CPU is the mean process time around kv_put,
excluding payload generation. Wall time includes the CPU timer calls.
A is 85088ae6 and B is the direct encoder.

| Profile | Bytes | CPU µs A/B | p50 ms A/B | p99 ms A/B |
|---|---:|---:|---:|---:|
| Ordinary | 64 | 92.16/91.41 | 3.97/3.98 | 4.93/6.06 |
| Ordinary | 1024 | 92.96/89.05 | 3.98/3.98 | 4.20/5.88 |
| Ordinary | 16384 | 219.84/152.50 | 3.89/3.90 | 5.00/4.69 |
| Ordinary | 65536 | 549.76/314.91 | 4.58/4.58 | 5.09/4.78 |
| Economy | 64 | 97.54/99.14 | 3.98/3.98 | 4.23/4.17 |
| Economy | 1024 | 117.65/111.56 | 3.98/3.97 | 4.18/4.19 |
| Economy | 16384 | 245.40/174.66 | 3.90/3.90 | 5.94/4.92 |
| Economy | 65536 | 522.85/304.63 | 4.58/4.58 | 5.62/4.85 |

The larger values consistently cost less client CPU in the second run.
The median latency barely changed. Ordinary small-write p99 increased
here, including on the control. Tail results depend on only a few slow
requests and differed across the two designs. No general latency gain
is established.

## Reproduction

For the archived results run `python3.15 -B review.py` here.
For a new series set SERVER to the absolute path of a trusted local
emda-server executable. From the repository root at this change run

```sh
set -eu
root=$PWD
base=$root/benchmarks/results
out=$(mktemp -d)
cp "$base/2026-12-14-python-point-put/"*.py "$out/"
git show 85088ae6:sdk/python/emda_db.py >"$out/A.py"
cp sdk/python/emda_db.py "$out/B.py"
cd "$out"
for arm in A B; do
  mkdir -p "$arm/sdk/python"
  cp "$arm.py" "$arm/sdk/python/emda_db.py"
  ln -s "$SERVER" "$arm/server"
done
python3.15 -B encode.py >mac.json
PYTHONPATH="$root/scripts:$base/2026-12-12-payload:$base/2026-12-12-put" \
  python3.15 -B tls.py >tls.jsonl
PYTHONPATH="$root/scripts:$base/2026-12-12-payload" python3.15 -B interleave.py >paired.json
gzip -n paired.json
python3.15 -B review.py
```
