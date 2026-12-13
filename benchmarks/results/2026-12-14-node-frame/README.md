# Node session request framing on macOS arm64

Node 24.19.0, baseline `2b8bb0bd`, candidate SDK in this commit. The
candidate writes UTF-8 into the final length-prefixed frame and checks the
number of bytes written. Batch key validation now measures the byte length
without allocating a Buffer per key. This avoids one temporary body Buffer
and its copy per request, plus 16 key Buffers for a 16-entry batch.

| Keys × bytes | Prefix | Wall µs/request old → new | Process CPU µs/request old → new | Lower CPU in pairs |
|---|---|---:|---:|---:|
| 1 × 64 | k | 1.924 → 1.905 | 2.538 → 2.531 | 9/20 |
| 16 × 64 | k | 4.997 → 4.934 | 5.685 → 5.540 | 15/20 |
| 16 × 4096 | k | 76.113 → 73.263 | 80.042 → 77.004 | 20/20 |
| 16 × 4096 | ç/🐈 | 212.508 → 209.247 | 218.838 → 215.553 | 20/20 |

Each cell reports the median of per-trial means. The timer includes
Session.kvPutMany validation, encoding and handling a fixed successful reply
from a simulated socket. Each trial starts a fresh session, warms up 50
requests, then requests GC before timing. Each arm's last warmup and timed
frames must match the reference bytes. The review compares frame digests
across processes. CPU includes runtime threads. The A/A control shows
appreciable variation for tiny requests. Only the larger requests showed
consistent savings. This does not measure network, TLS, disk or server time.

## Replay

From the repository root with Node 24.19.0, run the following. Each file
uses five ABBA cycles per workload. In ba.jsonl arm A is the candidate.

```sh
set -eu
work=$(mktemp -d)
git show 2b8bb0bd:sdk/node/index.js > "$work/base.mjs"
cp "$work/base.mjs" "$work/control.mjs"
cp sdk/node/index.js "$work/new.mjs"
cp benchmarks/results/2026-12-14-node-frame/{measure.mjs,review.py} "$work/"
cd "$work"
node --expose-gc measure.mjs base.mjs control.mjs > aa.jsonl
node --expose-gc measure.mjs base.mjs new.mjs > ab.jsonl
node --expose-gc measure.mjs new.mjs base.mjs > ba.jsonl
python3 review.py
```

SDK SHA-256 digests in baseline and candidate order

```
95f113daf967cd101294bd21a6befceb2448cda020b52ebc250c1ec7df746f01
bd05bc0e120dbed20084ddc5754c3914a8de463436953be7a1ee0cae194227b1
```
