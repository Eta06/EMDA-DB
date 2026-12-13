"""Compare four simultaneous SQL readers on disposable TLS servers."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
import hashlib
import json
import math
import multiprocessing
from pathlib import Path
import secrets
import statistics
import tempfile
import sys
import time

from scripts import upgrade_drill as drill

PROFILES = ("ordinary", "economy")
CASES = {
    "two": (2, ("operator",) * 4),
    "three": (3, ("operator",) * 4),
    "mixed": (3, ("operator", "red", "blue", "denied")),
}
PROJECTIONS = (("id", "tenant", "label"), ("label", "id"), ("tenant", "label", "id"))
QUERIES = tuple(f"SELECT {', '.join(cols)} FROM items WHERE id = ?" for cols in PROJECTIONS)
DATA = {p: tuple(dict(id=i, tenant=("red", "blue")[i % 2], label=f"{p}-{i}-İ")
                 for i in range(128)) for p in PROFILES}
WARMUP = 48


def project(profile, tokens):
    spec = drill.build_project_spec(profile, tokens["operator"])
    spec["max_live_keys_per_store"] = 4096
    if profile == "economy":
        spec.update(economy_data_bytes=32 << 20, economy_sql=True)
    for name in ("red", "blue", "denied"):
        scope = {"sql_tables": {"other": "read"}}
        if name != "denied":
            scope = {"sql_tables": {"items": "read"}, "sql_row_filters": {
                "items": {"column": "tenant", "equals": name, "allow_writes": False}}}
        spec["credentials"].append(dict(
            id=name, role="read", expires_unix_seconds=drill.EXPIRES_FAR_FUTURE,
            token_sha256=hashlib.sha256(bytes.fromhex(tokens[name])).hexdigest(), scope=scope))
    return spec


def seed(client, data):
    with client.open_session() as session:
        session.sql("CREATE TABLE items (id INTEGER PRIMARY KEY, tenant TEXT, label TEXT)")
        for start in range(0, len(data), 16):
            batch = data[start:start+16]
            result = session.sql("INSERT INTO items VALUES " + ",".join(["(?,?,?)"] * len(batch)),
                                 [r[k] for r in batch for k in PROJECTIONS[0]])
            if result != {"status": "inserted", "rows": len(batch)}:
                raise AssertionError("seed failed")


def verify(name, row, columns, result):
    if name == "denied":
        raise AssertionError("table denial returned success")
    visible = name == "operator" or name == row["tenant"]
    rows = [[row[k] for k in columns]] if visible else []
    if (result != {"columns": list(columns), "rows": rows}
            or visible and any(type(a) is not type(b) for a, b in zip(result["rows"][0], rows[0]))):
        raise AssertionError(f"unexpected SQL result for {name}, id={row['id']}")
    return "visible" if visible else "hidden"


def setup_worker(sync):
    global barrier
    barrier = sync


def worker(lane, case, requests, options, pid, cpu_stat):
    sdk = drill.load_sdk(Path(__file__).resolve().parents[2])
    data = DATA[options["project"]]
    width, names = CASES[case]
    name = names[lane]
    resources = None
    if lane == 0 and sys.platform == "darwin":
        from scripts.benchmarks.macos_process_resources import ProcessResources
        resources = ProcessResources()

    def cpu():
        if lane == 0 and cpu_stat is not None:
            fields = dict(line.split() for line in cpu_stat.read_text().splitlines())
            return int(fields["usage_usec"]) * 1000
        if resources is None:
            return None
        sample = resources.snapshot(pid)
        return sample["user_ns"] + sample["system_ns"]

    times = []
    counts = {"visible": 0, "hidden": 0, "forbidden": 0}
    with sdk.Client(**options).open_session() as session:
        for step in range(-WARMUP, requests):
            if step == 0:
                barrier.wait()
                before_cpu = cpu()
                barrier.wait()
                start = time.perf_counter_ns()
            idx = (step + lane) % width
            row = data[(step * 37 + lane * 17) % len(data)]
            params = [row["id"]]
            before = time.perf_counter_ns()
            try:
                result = session.sql_read(QUERIES[idx], params)
            except sdk.ServerError as error:
                elapsed = time.perf_counter_ns() - before
                if name != "denied" or error.code != "forbidden":
                    raise
                outcome = "forbidden"
            else:
                elapsed = time.perf_counter_ns() - before
                outcome = verify(name, row, PROJECTIONS[idx], result)
            if step >= 0:
                counts[outcome] += 1
                times.append(elapsed)
        end = time.perf_counter_ns()
        barrier.wait()
        after_cpu = cpu()
        barrier.wait()
    times.sort()
    stats = dict(credential=name, **counts, p50_us=statistics.median(times)/1000,
                 p99_us=times[math.ceil(.99 * len(times))-1]/1000, max_us=times[-1]/1000)
    return stats, start, end, before_cpu, after_cpu


def measure(pool, options, case, requests, pid, cpu_stat):
    names = CASES[case][1]
    futures = [pool.submit(worker, lane, case, requests, options(name), pid, cpu_stat)
               for lane, name in enumerate(names)]
    results = [f.result() for f in futures]
    seconds = (max(r[2] for r in results) - min(r[1] for r in results)) / 1e9
    lanes = [r[0] for r in results]
    before, after = results[0][3:]
    cpu_ns = None if before is None else after - before
    # Expected denials participate in contention but are excluded from successful read rates.
    successes = sum(l["visible"] + l["hidden"] for l in lanes)
    return dict(lanes=lanes, seconds=seconds, reads_per_second=successes/seconds,
                server_cpu_ns=cpu_ns, cpu_interval_ns=[before, after])


def trial(binary, sdk, requests):
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        root = Path(tmp)
        recorder = []
        cert, key = drill.generate_self_signed_tls(root / "tls", recorder)
        tokens = {p: {n: secrets.token_hex(32) for n in CASES["mixed"][1]} for p in PROFILES}
        config = drill.write_server_config(
            root / "config.json", data_root=drill.make_private_dir(root / "data"),
            tls_cert=cert, tls_key=key, projects=[project(p, tokens[p]) for p in PROFILES])
        process, port = drill.start_server(stack, binary, config, "scope-load", recorder)
        return run_readers(stack, sdk, tokens, cert, port, requests, pid=process.pid)


def run_readers(stack, sdk, tokens, cert, port, requests, *, pid=None, cpu_stat=None):
    ctx = multiprocessing.get_context("spawn")
    pool = stack.enter_context(ProcessPoolExecutor(
        max_workers=4, mp_context=ctx, initializer=setup_worker,
        initargs=(ctx.Barrier(4, timeout=15),)))
    profiles = {}
    for profile in PROFILES:
        def options(name, p=profile):
            return dict(host="127.0.0.1", port=port, server_name="localhost",
                        project=p, credential=name, token=tokens[p][name],
                        ca_file=str(cert), timeout=5)
        seed(sdk.Client(**options("operator")), DATA[profile])
        profiles[profile] = {case: measure(pool, options, case, requests, pid, cpu_stat)
                             for case in CASES}
    return profiles


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--requests", type=int, default=1200)
    parser.add_argument("--cycles", type=int, default=4)
    args = parser.parse_args()
    sdk = drill.load_sdk(Path(__file__).resolve().parents[2])
    if not 128 <= args.requests <= sdk._MAX_SESSION_REQUESTS - WARMUP or args.cycles < 1:
        parser.error("need at least one cycle and 128 or more reads fitting one session per lane")
    binaries = {arm: getattr(args, arm).resolve(strict=True) for arm in ("baseline", "candidate")}
    hashes = {arm: hashlib.sha256(path.read_bytes()).hexdigest() for arm, path in binaries.items()}
    trials = []
    for arm in ("baseline", "candidate", "candidate", "baseline") * args.cycles:
        if hashlib.sha256(binaries[arm].read_bytes()).hexdigest() != hashes[arm]:
            raise RuntimeError("binary changed during comparison")
        trials.append(dict(arm=arm, profiles=trial(binaries[arm], sdk, args.requests)))
    print(json.dumps(dict(binaries=hashes, requests=args.requests, warmup=WARMUP,
                          cycles=args.cycles, trials=trials), indent=2))


if __name__ == "__main__":
    main()
