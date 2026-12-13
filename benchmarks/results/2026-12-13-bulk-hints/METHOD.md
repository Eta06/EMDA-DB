# Repeating the Linux hint comparison

Use an x86-64 Linux machine with cgroup v2, Docker, Python 3.10+,
Git and the images pinned in the referenced scripts. Allow downloads
during compilation. The measured containers use loopback only.
Use a private working directory on a disk-backed filesystem. From the
repository root at the commit containing this report, run the following
in Bash. Keep test compilation separate from the timed runs.

```bash
set -euo pipefail
r=$PWD/benchmarks/results/2026-12-13-bulk-hints
lab=$(mktemp -d /var/tmp/emda-hint.XXXXXXXX)
git archive HEAD Cargo.toml Cargo.lock src examples tests fuzz | tar xf - -C "$lab"
cp benchmarks/results/2026-12-13-page-groups/{pages.py,vacuum.c} "$lab/"
cp benchmarks/results/2026-12-13-unique-stream/build.sh "$lab/"
cp "$r"/{run.py,trial.sh,analyze.py,tests.sh} "$lab/"
cd "$lab"
sh tests.sh
gzip -dc "$r/probe.patch.gz" | git apply -
sh build.sh
python3 -B run.py --prepare
sh trial.sh
mkdir control
python3 -B run.py 64 64 4 >control/64-64.jsonl
python3 -B run.py 64 32 4 >control/64-32.jsonl
python3 -B analyze.py "$(sha256sum economy_index_bench | cut -d' ' -f1)" *.jsonl control/*.jsonl
```

For either prior experiment use a fresh directory and apply
`initial/variant.patch.gz` followed by `initial/probe.patch.gz`
instead of the final probe patch, after the production tests. Substitute
`second/` for `initial/` for the second experiment. All three binaries
used the same prepared fixture.
The driver evicts only fixture pages and checks residency of the large
files before each process. It reads process and cgroup metrics. The
two capacity settings include the page cache. Preparation and reclaim
use 768 MiB and are excluded from the read timing.

Within each binary A selects the previous implementation from 06af4abf
and B enables the variant. The measurement patch adds the switch only
to the probe. Each fresh process runs one warmup pass and one continuing
pass. Both passes draw from the seeded stream with replacement, using
16, 32 or 64 draws per 64-slot batch and repeating those draws cyclically
to fill the request. Even 64 draws can contain incidental repeats.
Every slot must match its full ordinal-specific 64-byte value. The
driver's BATCH environment variable means draws, not output slots.

The trials alternate ABBA twice per cell. Extended controls run four ABBA cycles. The
32-draw extension was added for the final variant only. Summaries take medians of per-process statistics.
Throughput counts returned slots including duplicates and includes input
generation and validation. Per-call timing covers the bounded store call
only. Each pass has 192 calls, so p99 is the second slowest. Total time
sums open and both passes per process before aggregation. End-of-pass RSS
and anonymous memory are samples. Cgroup peak covers the process and
file cache. A successful trial requires no OOM or OOM kill.

To check stored reports, run from this results directory with the hashes
in README.md. Verify the raw file checksums with `sha256sum -c SHA256SUMS`.
The program checks the binary identity reported in each row, arm order,
workload, completed passes, initial page eviction and memory events.
