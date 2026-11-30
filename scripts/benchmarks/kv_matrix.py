"""Run verified durable KV fixtures in rotating order on Linux."""

import argparse
from collections import defaultdict
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile

from .durable_kv_write import DEFAULT_REDIS_MEMORY_MIB, MAX_SCALE_KEYS
from .telemetry import parse_cpus

WORKLOADS = {"mixed": (1000, 1), "writes": (1000, 1), "batch": (1, 1000), "single": (1, 1)}


def run_case(command, fixture, timeout=240, extra_env=None):
    command = ["timeout", "--kill-after=5", str(timeout), *command]
    environment = dict(os.environ, TMPDIR=str(fixture))
    if extra_env:
        environment.update(extra_env)
    with tempfile.TemporaryFile() as output:
        pid = os.posix_spawnp(command[0], command, environment,
                             file_actions=[(os.POSIX_SPAWN_DUP2, output.fileno(), 1)])
        _, status, usage = os.wait4(pid, 0)
        if status != 0:
            raise subprocess.CalledProcessError(os.waitstatus_to_exitcode(status), command)
        output.seek(0)
        result = json.load(output)
    return result, dict(cpu_seconds=usage.ru_utime + usage.ru_stime)


def validate(result, engine, clients, requests, batch, mixed, versions):
    expected = (engine, clients, requests, batch, clients * requests * batch)
    actual = tuple(result.get(key) for key in (
        "engine", "clients", "requests_per_client", "keys_per_request", "verified_after_reopen"
    ))
    if actual != expected or result.get("wall_ns", 0) <= 0:
        raise ValueError(f"Incorrect workload or reopen result: {actual!r}")
    version = result.get("sqlite_version") if engine == "sqlite" else result.get("engine_version")
    if isinstance(version, list):
        version = ".".join(map(str, version))
    if engine in versions and version != versions[engine]:
        raise ValueError(f"{engine} reported {version!r}, expected {versions[engine]!r}")
    fields = ["samples_ns", "read_samples_ns"] if mixed else ["samples_ns"]
    if not mixed and "read_samples_ns" in result:
        raise ValueError("Unexpected read samples in a write-only workload")
    pre_reopen = result.get("pre_reopen_peak_rss_kib")
    if pre_reopen is not None:
        peak = result.get("peak_rss_kib")
        if type(pre_reopen) is not int or type(peak) is not int or not 0 < pre_reopen <= peak:
            raise ValueError(f"Incorrect pre-reopen peak RSS for {engine}")
    if "reopen_verify_ns" in result:
        reopen_verify = result["reopen_verify_ns"]
        if type(reopen_verify) is not int or reopen_verify <= 0:
            raise ValueError(f"Incorrect reopen verification time for {engine}")
    if "reopen_ns" in result or "verify_ns" in result:
        phases = (result.get("reopen_ns"), result.get("verify_ns"))
        if (any(type(elapsed) is not int or elapsed < 0 for elapsed in phases)
                or sum(phases) != result.get("reopen_verify_ns")):
            raise ValueError(f"Incorrect reopen and verification phase times for {engine}")
    for field in fields:
        samples = result.get(field, ())
        if len(samples) != clients or any(
            len(client) != requests or any(type(value) is not int or value < 0 for value in client)
            for client in samples
        ):
            raise ValueError(f"Incorrect {field} for {engine}")


def validate_redis_memory(result, memory_mib):
    if result.get("service", {}).get("memory_limit_bytes") != memory_mib << 20:
        raise ValueError("Redis did not report the requested container memory limit")


def compare_competitors(results, comparisons, competitors):
    def timings(result):
        samples = sorted(value for client in result["samples_ns"] for value in client)
        middle = len(samples) // 2
        p50 = (samples[middle - 1] + samples[middle]) / 2 if len(samples) % 2 == 0 else samples[middle]
        return p50, samples[math.ceil(.99 * len(samples)) - 1], result["wall_ns"]

    pairs = [
        (timings(result), {engine: timings(other) for engine, other in opponents.items()})
        for result, opponents in zip(results, comparisons)
    ]
    per_competitor = {}
    for engine in competitors:
        medians = [ours[0] - opponents[engine][0] for ours, opponents in pairs]
        tails = [ours[1] - opponents[engine][1] for ours, opponents in pairs]
        windows = [ours[2] - opponents[engine][2] for ours, opponents in pairs]
        per_competitor[engine] = dict(
            transport="loopback TCP" if engine == "redis" else "embedded",
            write_p50_wins=sum(delta < 0 for delta in medians),
            write_p99_wins=sum(delta < 0 for delta in tails),
            completion_wins=sum(delta < 0 for delta in windows),
            median_paired_write_p50_delta_us=statistics.median(medians) / 1000,
            median_paired_write_p99_delta_us=statistics.median(tails) / 1000,
            median_paired_completion_delta_ms=statistics.median(windows) / 1e6,
        )
    return dict(
        rounds=len(pairs),
        write_p50_wins=sum(ours[0] < min(other[0] for other in opponents.values()) for ours, opponents in pairs),
        completion_wins=sum(ours[2] < min(other[2] for other in opponents.values()) for ours, opponents in pairs),
        per_competitor=per_competitor,
    )


def latency_us(results, field):
    samples = sorted(value for result in results for client in result.get(field, ()) for value in client)
    if not samples:
        return None, None
    percentiles = (.5, .95, .99, .999, .9999)
    values = [samples[math.ceil(p * len(samples)) - 1] / 1000 for p in percentiles]
    return values[:3], values[3:]


def summary(cases):
    dimensions = defaultdict(list)
    paired = defaultdict(dict)
    competitors = ("sqlite", "lmdb", "redis")
    for case in cases:
        dimensions[case["workload"], case["clients"], case["variant"]].append(case)
        if case["variant"] in competitors:
            paired[case["workload"], case["clients"], case["round"]][case["variant"]] = case["result"]
    for (workload, clients, variant), runs in dimensions.items():
        results = [case["result"] for case in runs]
        write_latency, write_tail = latency_us(results, "samples_ns")
        read_latency, read_tail = latency_us(results, "read_samples_ns")
        median_wall = statistics.median(result["wall_ns"] for result in results)
        rss = [result["peak_rss_kib"] for result in results if result.get("peak_rss_kib") is not None]
        server_rss = [result["server_peak_rss_kib"] for result in results
                      if result.get("server_peak_rss_kib") is not None]
        server_cpu = []
        for result in results:
            before = result.get("resources_before", {}).get("server_cgroup_cpu")
            after = result.get("resources_after", {}).get("server_cgroup_cpu")
            if before and after:
                server_cpu.append((after["usage_usec"] - before["usage_usec"]) / 1e6)
        requests = results[0]["requests_per_client"]
        batch = results[0]["keys_per_request"]
        cell = dict(
            workload=workload, clients=clients, variant=variant,
            write_p50_p95_p99_us=write_latency,
            read_p50_p95_p99_us=read_latency,
            write_p999_p9999_us=write_tail,
            read_p999_p9999_us=read_tail,
            median_wall_ms=median_wall / 1e6,
            median_entries_per_second=clients * requests * batch * 1e9 / median_wall,
            median_cpu_seconds=statistics.median(case["process"]["cpu_seconds"] for case in runs),
            median_peak_rss_kib=statistics.median(rss) if len(rss) == len(results) else None,
            median_server_cpu_seconds=statistics.median(server_cpu) if len(server_cpu) == len(results) else None,
            median_server_peak_rss_kib=statistics.median(server_rss) if len(server_rss) == len(results) else None,
        )
        if all(result.get("pre_reopen_peak_rss_kib") is not None for result in results):
            cell["median_pre_reopen_peak_rss_kib"] = statistics.median(
                result["pre_reopen_peak_rss_kib"] for result in results)
        if all("reopen_verify_ns" in result for result in results):
            cell["median_reopen_verify_ms"] = statistics.median(result["reopen_verify_ns"] for result in results) / 1e6
        if all("reopen_ns" in result and "verify_ns" in result for result in results):
            cell["median_reopen_ms"] = statistics.median(result["reopen_ns"] for result in results) / 1e6
            cell["median_verify_ms"] = statistics.median(result["verify_ns"] for result in results) / 1e6
        if variant in ("emda", "candidate"):
            comparisons = [paired.get((workload, clients, run["round"]), {}) for run in runs]
            if all(len(engines) == len(competitors) for engines in comparisons):
                cell["paired_competitor_comparison"] = compare_competitors(results, comparisons, competitors)
        yield cell


def case_order(workloads, counts, rounds, variants):
    for workload_index, workload in enumerate(workloads):
        for client_index, clients in enumerate(counts):
            for index in range(rounds):
                offset = (workload_index + client_index + index) % len(variants)
                for variant in variants[offset:] + variants[:offset]:
                    yield [workload, clients, index + 1, variant]


def load_verified_prefix(path, report, dimensions, engines):
    raw = path.read_bytes()
    previous = json.loads(raw)
    # Runtime limits may change on retry. The SQLite lock wait is part of a
    # measured request and remains part of the comparison settings.
    excluded = {
        "cases", "summary", "case_timeout_seconds", "case_order", "resumed_from_sha256", "failure",
    }
    current_settings = {key: value for key, value in report.items() if key not in excluded}
    old_settings = {key: value for key, value in previous.items() if key not in excluded}
    existing = previous["cases"]
    old_settings.setdefault("redis_memory_mib", DEFAULT_REDIS_MEMORY_MIB)
    # A failed Redis attempt contributes no samples. A larger container can
    # then recover the run without discarding completed embedded cases.
    if not any(case["variant"] == "redis" for case in existing):
        old_settings["redis_memory_mib"] = report["redis_memory_mib"]
    if old_settings != current_settings:
        raise ValueError("Prior matrix engine revisions or fixture settings differ")
    if "case_order" in previous and previous["case_order"] != report["case_order"]:
        raise ValueError("Prior matrix case order differs")
    prior_order = [[case[key] for key in ("workload", "clients", "round", "variant")] for case in existing]
    if prior_order != report["case_order"][:len(existing)]:
        raise ValueError("Prior matrix cases are not a prefix of the requested rotation")
    for case in existing:
        work = case["workload"]
        requests, batch = dimensions[work]
        engine, _ = engines[case["variant"]]
        result = case["result"]
        validate(result, engine, case["clients"], requests, batch, work == "mixed", report["versions"])
        if engine == "redis":
            validate_redis_memory(result, report["redis_memory_mib"])
        sqlite_timeout = report["sqlite_busy_timeout_seconds"]
        if (engine == "sqlite" and sqlite_timeout is not None
                and result.get("sqlite_busy_timeout_seconds") != sqlite_timeout):
            raise ValueError("Prior SQLite case used a different busy timeout")
        cpu_seconds = case["process"]["cpu_seconds"]
        if type(cpu_seconds) not in (float, int) or not math.isfinite(cpu_seconds) or cpu_seconds < 0:
            raise ValueError("Prior matrix case has invalid process CPU time")
    report["resumed_from_sha256"] = hashlib.sha256(raw).hexdigest()
    return existing


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--baseline-preallocated", action="store_true")
    parser.add_argument("--candidate-preallocated", action="store_true")
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--resume-from", type=Path,
                        help="reuse the verified prefix of a prior partial matrix")
    parser.add_argument("--revision", required=True)
    parser.add_argument("--candidate-revision")
    parser.add_argument("--clients", nargs="+", type=int, choices=(1, 3, 8, 16), default=(1, 3, 16))
    parser.add_argument("--workloads", nargs="+", choices=tuple(WORKLOADS), default=("mixed",))
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--scale-requests-per-client", type=int,
                        help="stream this many requests per client for mixed, writes and batch")
    parser.add_argument("--case-timeout", type=int, default=240)
    parser.add_argument("--client-cpus", default="0-1")
    parser.add_argument("--server-cpus", default="2-3")
    parser.add_argument("--redis-image", required=True)
    parser.add_argument("--redis-memory-mib", type=int, default=DEFAULT_REDIS_MEMORY_MIB,
                        help="Docker memory limit in MiB for the Redis fixture (default 2048)")
    parser.add_argument("--sqlite-version", required=True)
    parser.add_argument("--sqlite-binary", type=Path,
                        help="use a separate pinned executable for SQLite")
    parser.add_argument("--sqlite-revision", help="source revision for --sqlite-binary")
    parser.add_argument("--sqlite-busy-timeout", type=int,
                        help="SQLite lock wait in seconds, included in timed requests")
    parser.add_argument("--redis-version", required=True)
    parser.add_argument("--lmdb-version", required=True)
    args = parser.parse_args()
    if (not 1 <= args.rounds <= 20 or bool(args.candidate) != bool(args.candidate_revision)
            or (args.candidate_preallocated and not args.candidate)
            or len(set(args.clients)) != len(args.clients)
            or len(set(args.workloads)) != len(args.workloads)):
        parser.error("Invalid rounds, duplicate dimensions, or missing candidate revision")
    if args.case_timeout <= 0:
        parser.error("case timeout must be positive")
    if args.redis_memory_mib < 1:
        parser.error("--redis-memory-mib must be positive")
    if bool(args.sqlite_binary) != bool(args.sqlite_revision):
        parser.error("--sqlite-binary and --sqlite-revision must be supplied together")
    if args.sqlite_busy_timeout is not None and not 1 <= args.sqlite_busy_timeout <= 2_147_483:
        parser.error("SQLite busy timeout must be between 1 and 2147483 seconds")
    dimensions = {workload: WORKLOADS[workload] for workload in args.workloads}
    if args.scale_requests_per_client is not None:
        for workload, (_, batch) in dimensions.items():
            if workload != "single":
                dimensions[workload] = (args.scale_requests_per_client, batch)
    if any(not 1 <= max(args.clients) * requests * batch <= MAX_SCALE_KEYS
           for requests, batch in dimensions.values()):
        parser.error(f"fixture must contain between 1 and {MAX_SCALE_KEYS:,} keys")
    allowed = os.sched_getaffinity(0)
    client_cpus, server_cpus = map(parse_cpus, (args.client_cpus, args.server_cpus))
    if client_cpus & server_cpus or not (client_cpus | server_cpus) <= allowed:
        parser.error("Client and Redis CPU sets must be disjoint and available")
    os.sched_setaffinity(0, client_cpus)
    fixture = args.directory.resolve(strict=True)
    if not fixture.is_dir():
        parser.error("Benchmark fixture path must be a directory")
    versions = {name: getattr(args, name + "_version") for name in ("sqlite", "redis", "lmdb")}
    binary = args.binary.resolve(strict=True)
    sqlite_binary = args.sqlite_binary.resolve(strict=True) if args.sqlite_binary else binary
    variants = [("emda", "emda", binary), ("sqlite", "sqlite", sqlite_binary),
                ("lmdb", "lmdb", None), ("redis", "redis", None)]
    binaries = {"baseline": (binary, args.revision)}
    if args.sqlite_binary:
        binaries["sqlite"] = (sqlite_binary, args.sqlite_revision)
    if args.candidate:
        candidate = args.candidate.resolve(strict=True)
        variants.append(("candidate", "emda", candidate))
        binaries["candidate"] = (candidate, args.candidate_revision)
    engines = {variant: (engine, executable) for variant, engine, executable in variants}
    order = list(case_order(args.workloads, args.clients, args.rounds, list(engines)))
    report = dict(
        platform=platform.platform(),
        filesystem=subprocess.check_output(["findmnt", "-T", str(fixture), "-n", "-o", "FSTYPE"], text=True).strip(),
        binaries={name: dict(revision=revision, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
                  for name, (path, revision) in binaries.items()},
        client_cpus=sorted(client_cpus), server_cpus=sorted(server_cpus),
        versions=versions, redis_image=args.redis_image, cases=[],
        baseline_preallocated=args.baseline_preallocated,
        candidate_preallocated=args.candidate_preallocated,
        scale_requests_per_client=args.scale_requests_per_client,
        case_timeout_seconds=args.case_timeout,
        sqlite_busy_timeout_seconds=args.sqlite_busy_timeout,
        redis_memory_mib=args.redis_memory_mib,
        case_order=order,
    )
    if args.resume_from:
        report["cases"] = load_verified_prefix(args.resume_from, report, dimensions, engines)
        print(f"Preserved {len(report['cases'])} verified cases", file=sys.stderr, flush=True)
    with args.output.open("x") as output:
        try:
            for position in range(len(report["cases"]), len(order)):
                workload, clients, round_number, variant = order[position]
                engine, executable = engines[variant]
                requests, batch = dimensions[workload]
                scaled = args.scale_requests_per_client is not None and workload != "single"
                if executable:
                    command = [str(executable), engine]
                else:
                    command = [sys.executable, "-m", "scripts.benchmarks.durable_kv_write", engine, str(fixture)]
                command.extend(map(str, (clients, requests, batch)))
                if engine == "redis":
                    command.extend(["--redis-image", args.redis_image, "--server-cpus", args.server_cpus,
                                    "--redis-memory-mib", str(args.redis_memory_mib)])
                if engine == "lmdb":
                    command.extend(["--lmdb-series", versions["lmdb"].split(".")[0]])
                if workload == "mixed":
                    command.append("--read-after-write")
                if ((variant == "candidate" and args.candidate_preallocated)
                        or (variant == "emda" and args.baseline_preallocated)):
                    command.append("--preallocated")
                if scaled:
                    command.append("--scale")
                sqlite_timeout = args.sqlite_busy_timeout if engine == "sqlite" else None
                environment = None if sqlite_timeout is None else {
                    "EMDA_BENCH_SQLITE_BUSY_TIMEOUT_SECONDS": str(sqlite_timeout),
                }
                result, process = run_case(command, fixture, args.case_timeout, environment)
                validate(result, engine, clients, requests, batch, workload == "mixed", versions)
                if engine == "redis":
                    validate_redis_memory(result, args.redis_memory_mib)
                if sqlite_timeout is not None and result.get("sqlite_busy_timeout_seconds") != sqlite_timeout:
                    raise ValueError("SQLite did not report the requested busy timeout")
                report["cases"].append(dict(workload=workload, clients=clients, variant=variant,
                                            round=round_number, result=result, process=process))
                pairs = result["verified_after_reopen"]
                latency, _ = latency_us([result], "samples_ns")
                percentiles = "/".join(f"{value:.1f}" for value in latency)
                rate = pairs * 1e9 / result["wall_ns"]
                scope = "client" if engine == "redis" else "process"
                rss = result.get("peak_rss_kib")
                memory = f" / {scope} peak RSS {rss / 1024:.2f} MiB" if rss is not None else ""
                print(f"Case {position + 1}/{len(order)} / {workload} / {clients} clients / "
                      f"round {round_number} / {variant} exact reopen count {pairs:,} / "
                      f"write p50/p95/p99 {percentiles} µs / {rate:,.0f} keys/s / "
                      f"{scope} CPU {process['cpu_seconds']:.3f} s{memory}",
                      file=sys.stderr, flush=True)
        except Exception as error:
            report["failure"] = dict(case=order[position], error_type=type(error).__name__)
            if isinstance(error, subprocess.CalledProcessError):
                report["failure"]["returncode"] = error.returncode
            raise
        finally:
            report["summary"] = list(summary(report["cases"]))
            json.dump(report, output, separators=(",", ":"))
            output.write("\n")


if __name__ == "__main__":
    main()
