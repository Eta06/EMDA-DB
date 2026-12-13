# Streaming the atomic KV request once

At 4 KiB per value the revised server used less CPU during the write
loop in 11 of 16 ordinary pairs and 15 of 16 economy pairs. The
ordinary [longer run](tail.json) confirmed the CPU reduction in 11
of 12 pairs. Throughput and tails varied more. We kept the change
for the CPU savings. These trials do not establish a p99 improvement.

| Profile | Bytes/value | Requests/trial | Server CPU µs/commit A → B | Keys/s A → B | p50 µs A → B | p99 µs A → B |
|---|---:|---:|---:|---:|---:|---:|
| Ordinary | 64 | 128 | 249 → 238 | 10258 → 10991 | 1422 → 1391 | 2682 → 2660 |
| Economy | 64 | 128 | 255 → 252 | 10470 → 10946 | 1423 → 1431 | 2966 → 2641 |
| Ordinary | 4096 | 128 | 725 → 683 | 5906 → 5734 | 2636 → 2671 | 4434 → 4867 |
| Economy | 4096 | 128 | 820 → 667 | 5536 → 5663 | 2832 → 2718 | 4932 → 4848 |
| Ordinary | 4096 | 512 | 746 → 623 | 5663 → 6259 | 2725 → 2436 | 5286 → 4827 |

In the short ordinary 4 KiB series median throughput fell 2.9% and
median p99 increased 9.8%. We followed up with 12 pairs of 512
requests, raising the ordinary log quota from 16 to 64 MiB for
8,192 keys per trial. Median throughput rose 10.5% in this series
but p99 improved in only six pairs. All 458,752 values across the
three series matched after restart.

## Change and coverage

The SDKs emit `"op":"kv_put_many","entries":[`. When this spelling
immediately precedes the first array in the first 1,024 bytes, the
candidate tries a strict decode of the whole envelope and operation.
The bounded visitor moves each validated object directly into the
batch. Other orders, escaped tags and failed attempts use the general
parser. A rejected attempt can cost an extra parse. Shape checks still
limit a batch to 64 entries. Duplicate-key, access, hex and durability
checks still happen at their existing stages.

The differential test compares serialized results or failure classes
against the general parser across truncated and mutated frames, tag
changes, duplicate fields, large values and alternate encodings.
Both parsers share the entry visitor. Separate protocol tests cover
that visitor, including early rejection of the 65th entry.

## Measurement

[Initial trials](results.json) and [reverse trials](reverse.json) include both binary digests and the
Python SDK digest. Linux x86-64 on Atlas, ext4, one container with
2 CPUs and 512 MiB including the Python driver. Source A was
`c7176fa7`. B used the same export with only
`src/bin/emda_server/protocol.rs` replaced. The extra Rust tests
are outside the production build.

One fresh server per trial, one persistent Python TLS session, one
untimed warmup insert. Each timed loop writes 128 atomic requests
of 16 new keys. The server process CPU clock covers the loop including
TLS, parsing, storage work and background threads. The clock excludes
client CPU, startup and verification. Request time includes client
encoding and waiting for the durable reply. Every trial restarts the
server and checks all 2,048 values. This is a clean restart.

Each series has eight A/B pairs per size and profile, four in each order. The
profile running first alternates. The second series reverses size and arm order.
Reported numbers are medians of trial metrics. The request p99 is the
second slowest of 128 requests. Shared storage and CPU variability
limit conclusions about tails and small throughput differences.
There is no contention, Harbor routing or mixed traffic in this probe.

## Reproduction

In a fresh export of A with the pinned images cached, copy the shell
and Python probes here to the export root. Set CANDIDATE_PROTOCOL to
the absolute path of the revised protocol.rs, then run

```sh
set -eu
sh build.sh
cp target/release/emda-server baseline
cp "$CANDIDATE_PROTOCOL" src/bin/emda_server/protocol.rs
sh build.sh
sh run.sh >results.json
sh variants.sh
python3 review.py
sh live.sh
```
