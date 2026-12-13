"""Single-client atomic insert mode for the disposable Docker lab."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
from time import perf_counter_ns

from .cli import _build_adapter, build_parser


def cpu_sample(embedded):
    def usage(path):
        return int(dict(line.split() for line in Path(path).read_text().splitlines())["usage_usec"])

    sample = {"client": usage("/sys/fs/cgroup/cpu.stat")}
    if not embedded:
        sample["server"] = usage("/worker-cpu.stat")
    return sample


def measure(adapter, count, size, width, *, sample_cpu=None):
    adapter.prepare_round(0)
    # Redis and EMDA add the isolation prefix inside the worker.
    prefix = "kvbench_disposable_trial_r0:"
    sql = adapter.engine in ("postgres", "sqlite")
    if not sql and adapter._round_prefix != prefix:
        raise ValueError("inconsistent key prefixes")
    digest = hashlib.sha256()
    rows = []
    for i in range(count + width):
        key = f"k{i:07}"
        value = hashlib.shake_256(i.to_bytes(8, "big")).digest(size)
        digest.update((prefix + key).encode())
        digest.update(value)
        rows.append((prefix + key if sql else key, value))
    chunks = [rows[i:i+width] for i in range(0, count, width)]
    samples = []
    with closing(adapter.open_worker(0)) as worker:
        worker.put_many(rows[count:])
        if sample_cpu:
            initial = sample_cpu()
        start = perf_counter_ns()
        for chunk in chunks:
            before = perf_counter_ns()
            worker.put_many(chunk)
            samples.append(perf_counter_ns() - before)
        elapsed = perf_counter_ns() - start
        if sample_cpu:
            final = sample_cpu()
            if final.keys() != initial.keys() or any(final[k] < initial[k] for k in initial):
                raise ValueError("inconsistent write CPU counters")
    with closing(adapter.reopen_for_verification()) as reader:
        for key, expected in rows:
            if reader.get(key) != expected:
                raise ValueError(f"atomic insert readback mismatch at {key}")
    ordered = sorted(samples)
    result = dict(workload="atomic-insert", profile=adapter.engine_profile(),
                keys=count, width=width, value_bytes=size, verified=len(rows),
                warmup_keys=width, digest_sha256=digest.hexdigest(),
                wall_ns=elapsed, keys_s=count * 1e9 / elapsed, commit_ns=samples,
                p50_us=ordered[(len(samples)-1)//2] / 1000,
                p99_us=ordered[(99*len(samples)-1)//100] / 1000)
    if sample_cpu:
        result["write_cpu_us"] = {"before": initial, "after": final}
    return result


def main():
    args = build_parser().parse_args()
    print(json.dumps(measure(_build_adapter(args), args.ops_per_client,
                             args.value_bytes, int(os.environ["ATOMIC_WIDTH"]),
                             sample_cpu=lambda: cpu_sample(args.engine == "sqlite"))))
    return 0
